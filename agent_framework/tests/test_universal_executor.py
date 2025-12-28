"""Tests for Universal Workflow Executor and related components."""

import json
import tempfile
import time
from datetime import datetime
from pathlib import Path
from unittest.mock import Mock, MagicMock, patch

import pytest

from agent_framework.core import (
    ExecutionContext,
    ExecutionStatus,
    ExecutionMode,
    SubtaskResult,
    WorkflowResult,
    DependencyGraph,
    UniversalWorkflowExecutor,
    WorkflowExecutionError,
    ComponentInstantiationError,
    TokenBudgetExceededError,
    StructuredLogger,
    LogContext,
    register_component,
    BaseLLMComponent,
    SchemaManager,
)


class TestExecutionContext:
    """Test suite for ExecutionContext dataclass."""

    def test_initialization(self):
        """Test default initialization."""
        ctx = ExecutionContext()

        assert ctx.execution_id is not None
        assert ctx.workflow_id == ""
        assert ctx.workflow_input == {}
        assert ctx.results == {}
        assert ctx.completed_subtasks == set()
        assert ctx.failed_subtasks == set()
        assert ctx.recursion_depth == 0
        assert ctx.total_tokens_used == 0
        assert ctx.token_budget == 20000

    def test_get_data_at_path_workflow_input(self):
        """Test JSONPath resolution for workflow input."""
        ctx = ExecutionContext(
            workflow_input={
                "text": "hello world",
                "options": {"level": 3, "tags": ["a", "b"]}
            }
        )

        assert ctx.get_data_at_path("$.workflow_input.text") == "hello world"
        assert ctx.get_data_at_path("$.workflow_input.options.level") == 3
        assert ctx.get_data_at_path("$.workflow_input.options.tags") == ["a", "b"]
        assert ctx.get_data_at_path("$.workflow_input.nonexistent") is None

    def test_get_data_at_path_results(self):
        """Test JSONPath resolution for subtask results."""
        ctx = ExecutionContext(
            results={
                "step_1": {"entities": ["a", "b"], "score": 0.9},
                "step_2": {"summary": "test"}
            }
        )

        assert ctx.get_data_at_path("$.results.step_1.entities") == ["a", "b"]
        assert ctx.get_data_at_path("$.results.step_1.score") == 0.9
        assert ctx.get_data_at_path("$.results.step_2.summary") == "test"

    def test_get_data_at_path_current(self):
        """Test JSONPath resolution for current item (recursion)."""
        ctx = ExecutionContext(
            current_item={"name": "test", "value": 42},
            current_item_index=5
        )

        assert ctx.get_data_at_path("$.current.item") == {"name": "test", "value": 42}
        assert ctx.get_data_at_path("$.current.index") == 5

    def test_set_result(self):
        """Test storing subtask results."""
        ctx = ExecutionContext()
        output = {"result": "success"}

        ctx.set_result("task_1", output)

        assert ctx.results["task_1"] == output
        assert "task_1" in ctx.completed_subtasks

    def test_mark_failed(self):
        """Test marking subtask as failed."""
        ctx = ExecutionContext()
        error = {"code": "ERR001", "message": "Test error"}

        ctx.mark_failed("task_1", error)

        assert "task_1" in ctx.failed_subtasks
        assert ctx.results["task_1"]["_error"] == error

    def test_mark_skipped(self):
        """Test marking subtask as skipped."""
        ctx = ExecutionContext()

        ctx.mark_skipped("task_1", "Condition not met")

        assert "task_1" in ctx.skipped_subtasks
        assert ctx.results["task_1"]["_skipped"] is True
        assert ctx.results["task_1"]["_reason"] == "Condition not met"

    def test_is_complete(self):
        """Test completion checking."""
        ctx = ExecutionContext()

        assert ctx.is_complete("task_1") is False

        ctx.completed_subtasks.add("task_1")
        assert ctx.is_complete("task_1") is True

        ctx.failed_subtasks.add("task_2")
        assert ctx.is_complete("task_2") is True

        ctx.skipped_subtasks.add("task_3")
        assert ctx.is_complete("task_3") is True

    def test_can_execute(self):
        """Test dependency checking."""
        ctx = ExecutionContext()
        ctx.completed_subtasks.add("dep_1")
        ctx.completed_subtasks.add("dep_2")

        # No dependencies
        assert ctx.can_execute("task_1", []) is True

        # All dependencies complete
        assert ctx.can_execute("task_2", ["dep_1", "dep_2"]) is True

        # Missing dependency
        assert ctx.can_execute("task_3", ["dep_1", "dep_3"]) is False

        # Already complete
        ctx.completed_subtasks.add("task_4")
        assert ctx.can_execute("task_4", []) is False

    def test_has_budget(self):
        """Test token budget checking."""
        ctx = ExecutionContext(token_budget=1000, total_tokens_used=800)

        assert ctx.has_budget() is True
        assert ctx.has_budget(199) is True
        assert ctx.has_budget(200) is True
        assert ctx.has_budget(201) is False

    def test_add_tokens(self):
        """Test adding to token count."""
        ctx = ExecutionContext()

        ctx.add_tokens(100)
        assert ctx.total_tokens_used == 100

        ctx.add_tokens(50)
        assert ctx.total_tokens_used == 150

    def test_create_child_context(self):
        """Test creating child context for recursion."""
        parent = ExecutionContext(
            execution_id="parent-id",
            workflow_id="test-workflow",
            workflow_input={"data": "value"},
            results={"step_1": {"output": "result"}},
            token_budget=1000,
            total_tokens_used=100
        )

        child = parent.create_child_context({"item": "test"}, 3)

        assert child.execution_id.startswith("parent-id-")
        assert child.workflow_id == "test-workflow"
        assert child.workflow_input == {"data": "value"}
        assert child.current_item == {"item": "test"}
        assert child.current_item_index == 3
        assert child.recursion_depth == 1
        assert child.token_budget == 1000
        assert child.total_tokens_used == 100
        assert child.parent_context == parent

    def test_to_dict(self):
        """Test serialization to dictionary."""
        ctx = ExecutionContext(
            execution_id="test-id",
            workflow_id="test-workflow",
            workflow_input={"key": "value"},
            results={"step_1": {"output": "data"}}
        )
        ctx.completed_subtasks.add("step_1")

        result = ctx.to_dict()

        assert result["execution_id"] == "test-id"
        assert result["workflow_id"] == "test-workflow"
        assert result["workflow_input"] == {"key": "value"}
        assert "step_1" in result["completed_subtasks"]


class TestSubtaskResult:
    """Test suite for SubtaskResult dataclass."""

    def test_initialization(self):
        """Test default initialization."""
        result = SubtaskResult(
            subtask_id="test_task",
            status=ExecutionStatus.SUCCESS
        )

        assert result.subtask_id == "test_task"
        assert result.status == ExecutionStatus.SUCCESS
        assert result.output is None
        assert result.attempts == 1
        assert result.execution_time_ms == 0

    def test_to_dict(self):
        """Test serialization."""
        result = SubtaskResult(
            subtask_id="test_task",
            status=ExecutionStatus.SUCCESS,
            output={"result": "data"},
            attempts=2,
            execution_time_ms=1500,
            tokens_used=100,
            confidence=0.9,
            started_at=datetime(2024, 1, 1, 12, 0, 0),
            completed_at=datetime(2024, 1, 1, 12, 0, 1)
        )

        d = result.to_dict()

        assert d["subtask_id"] == "test_task"
        assert d["status"] == "success"
        assert d["output"] == {"result": "data"}
        assert d["metadata"]["attempts"] == 2
        assert d["metadata"]["execution_time_ms"] == 1500


class TestDependencyGraph:
    """Test suite for DependencyGraph."""

    def test_add_node(self):
        """Test adding nodes."""
        graph = DependencyGraph()

        graph.add_node("task_1", {"name": "Task 1"})
        graph.add_node("task_2", {"name": "Task 2"})

        assert "task_1" in graph.nodes
        assert "task_2" in graph.nodes

    def test_add_edge(self):
        """Test adding dependency edges."""
        graph = DependencyGraph()
        graph.add_node("task_1", {})
        graph.add_node("task_2", {})

        # task_2 depends on task_1
        graph.add_edge("task_2", "task_1")

        assert "task_1" in graph.edges["task_2"]
        assert "task_2" in graph.reverse_edges["task_1"]

    def test_get_dependencies(self):
        """Test getting dependencies."""
        graph = DependencyGraph()
        graph.add_node("task_1", {})
        graph.add_node("task_2", {})
        graph.add_node("task_3", {})
        graph.add_edge("task_3", "task_1")
        graph.add_edge("task_3", "task_2")

        deps = graph.get_dependencies("task_3")

        assert "task_1" in deps
        assert "task_2" in deps

    def test_get_roots(self):
        """Test getting root nodes (no dependencies)."""
        graph = DependencyGraph()
        graph.add_node("task_1", {})
        graph.add_node("task_2", {})
        graph.add_node("task_3", {})
        graph.add_edge("task_3", "task_1")
        graph.add_edge("task_3", "task_2")

        roots = graph.get_roots()

        assert "task_1" in roots
        assert "task_2" in roots
        assert "task_3" not in roots

    def test_topological_sort(self):
        """Test topological sorting."""
        graph = DependencyGraph()
        graph.add_node("a", {})
        graph.add_node("b", {})
        graph.add_node("c", {})
        graph.add_node("d", {})

        # d depends on b and c
        # b depends on a
        # c depends on a
        graph.add_edge("d", "b")
        graph.add_edge("d", "c")
        graph.add_edge("b", "a")
        graph.add_edge("c", "a")

        sorted_nodes = graph.topological_sort()

        # a must come before b and c
        # b and c must come before d
        assert sorted_nodes.index("a") < sorted_nodes.index("b")
        assert sorted_nodes.index("a") < sorted_nodes.index("c")
        assert sorted_nodes.index("b") < sorted_nodes.index("d")
        assert sorted_nodes.index("c") < sorted_nodes.index("d")

    def test_topological_sort_cycle_detection(self):
        """Test that cycles are detected."""
        graph = DependencyGraph()
        graph.add_node("a", {})
        graph.add_node("b", {})
        graph.add_node("c", {})

        # Create cycle: a -> b -> c -> a
        graph.add_edge("a", "c")
        graph.add_edge("b", "a")
        graph.add_edge("c", "b")

        with pytest.raises(ValueError) as exc_info:
            graph.topological_sort()

        assert "circular" in str(exc_info.value).lower()

    def test_get_parallel_groups(self):
        """Test getting parallel execution groups."""
        graph = DependencyGraph()
        graph.add_node("a", {})
        graph.add_node("b", {})
        graph.add_node("c", {})
        graph.add_node("d", {})

        # a and b have no dependencies (can run in parallel)
        # c depends on a
        # d depends on a and b
        graph.add_edge("c", "a")
        graph.add_edge("d", "a")
        graph.add_edge("d", "b")

        groups = graph.get_parallel_groups()

        # First group: a, b (no dependencies)
        assert set(groups[0]) == {"a", "b"}
        # Second group: c, d (after a and b complete)
        assert set(groups[1]) == {"c", "d"}


class TestLogging:
    """Test suite for logging utilities."""

    def test_log_context(self):
        """Test LogContext creation and methods."""
        ctx = LogContext(
            execution_id="exec-123",
            workflow_id="workflow-456"
        )

        assert ctx.to_dict()["execution_id"] == "exec-123"
        assert ctx.to_dict()["workflow_id"] == "workflow-456"

    def test_log_context_with_subtask(self):
        """Test creating context with subtask."""
        ctx = LogContext(
            execution_id="exec-123",
            workflow_id="workflow-456"
        )

        new_ctx = ctx.with_subtask("task_1")

        assert new_ctx.subtask_id == "task_1"
        assert new_ctx.execution_id == "exec-123"

    def test_structured_logger(self):
        """Test StructuredLogger basic functionality."""
        logger = StructuredLogger(name="test_logger")
        ctx = LogContext(execution_id="test")
        logger.set_context(ctx)

        assert logger.get_context() == ctx

    def test_workflow_events(self):
        """Test workflow event logging methods."""
        logger = StructuredLogger(name="test_logger")

        # These should not raise
        logger.workflow_started("wf-1", "exec-1", 5)
        logger.workflow_completed("wf-1", "exec-1", "success", 1000, 500)
        logger.subtask_started("task_1", "component", 1)
        logger.subtask_completed("task_1", "success", 500, 100, 0.9)


class TestUniversalWorkflowExecutor:
    """Test suite for UniversalWorkflowExecutor."""

    @pytest.fixture
    def mock_llm_client(self):
        """Create a mock LLM client."""
        client = Mock()
        client.chat = Mock()
        client.chat.completions = Mock()
        return client

    @pytest.fixture
    def schema_setup(self):
        """Create temporary schema directory with workflow schema."""
        with tempfile.TemporaryDirectory() as tmpdir:
            schema_dir = Path(tmpdir)
            common_dir = schema_dir / "common"
            common_dir.mkdir()

            # Create minimal common schemas
            enums = {
                "$schema": "http://json-schema.org/draft-07/schema#",
                "$defs": {
                    "error_handling_strategy": {"type": "string", "enum": ["retry", "fail"]},
                    "confidence_score": {"type": "number"}
                }
            }
            with open(common_dir / "enums.json", "w") as f:
                json.dump(enums, f)

            metadata = {
                "$schema": "http://json-schema.org/draft-07/schema#",
                "$defs": {
                    "semantic_version_strict": {"type": "string"},
                    "workflow_metadata": {"type": "object"}
                }
            }
            with open(common_dir / "metadata.json", "w") as f:
                json.dump(metadata, f)

            execution = {
                "$schema": "http://json-schema.org/draft-07/schema#",
                "$defs": {
                    "execution_mode": {"type": "string"},
                    "result_aggregation": {"type": "object"},
                    "retry_config": {"type": "object"},
                    "timeout_config": {"type": "object"},
                    "data_mapping": {"type": "object"},
                    "execution_condition": {"type": "object"},
                    "jsonpath_reference": {"type": "string"}
                }
            }
            with open(common_dir / "execution.json", "w") as f:
                json.dump(execution, f)

            component_def = {
                "$schema": "http://json-schema.org/draft-07/schema#",
                "$defs": {
                    "component_definition": {"type": "object"},
                    "schema_definition": {"type": "object"}
                }
            }
            with open(common_dir / "component_definition.json", "w") as f:
                json.dump(component_def, f)

            workflow = {
                "$schema": "http://json-schema.org/draft-07/schema#",
                "$defs": {
                    "inherited_constraints": {"type": "object"}
                }
            }
            with open(common_dir / "workflow.json", "w") as f:
                json.dump(workflow, f)

            # Create minimal workflow definition schema
            workflow_schema = {
                "$schema": "http://json-schema.org/draft-07/schema#",
                "type": "object",
                "required": ["workflow_id", "name", "version", "subtasks"],
                "properties": {
                    "workflow_id": {"type": "string"},
                    "name": {"type": "string"},
                    "version": {"type": "string"},
                    "execution_mode": {"type": "string"},
                    "subtasks": {"type": "array"},
                    "global_config": {"type": "object"}
                }
            }
            with open(schema_dir / "workflow_definition_schema.json", "w") as f:
                json.dump(workflow_schema, f)

            schema_manager = SchemaManager(str(schema_dir))
            yield schema_manager

    def test_initialization(self, mock_llm_client, schema_setup):
        """Test executor initialization."""
        executor = UniversalWorkflowExecutor(
            llm_client=mock_llm_client,
            schema_manager=schema_setup
        )

        assert executor.llm_client == mock_llm_client
        assert executor.max_parallel_workers == 5

        executor.close()

    def test_validate_workflow_valid(self, mock_llm_client, schema_setup):
        """Test workflow validation with valid workflow."""
        executor = UniversalWorkflowExecutor(
            llm_client=mock_llm_client,
            schema_manager=schema_setup
        )

        workflow = {
            "workflow_id": "test-workflow",
            "name": "Test Workflow",
            "version": "1.0.0",
            "subtasks": [
                {
                    "subtask_id": "step_1",
                    "name": "Step 1",
                    "component": {
                        "component_name": "test",
                        "component_type": "custom",
                        "input_schema": {"type": "object"},
                        "output_schema": {"type": "object"},
                        "system_prompt": "You are a test component."
                    }
                }
            ]
        }

        is_valid, errors = executor.validate_workflow(workflow)

        assert is_valid is True
        assert len(errors) == 0

        executor.close()

    def test_build_dependency_graph(self, mock_llm_client, schema_setup):
        """Test dependency graph construction."""
        executor = UniversalWorkflowExecutor(
            llm_client=mock_llm_client,
            schema_manager=schema_setup
        )

        subtasks = [
            {"subtask_id": "a", "name": "A"},
            {"subtask_id": "b", "name": "B", "depends_on": ["a"]},
            {"subtask_id": "c", "name": "C", "depends_on": ["a"]},
            {"subtask_id": "d", "name": "D", "depends_on": ["b", "c"]}
        ]

        logger = StructuredLogger()
        graph = executor._build_dependency_graph(subtasks, logger)

        assert len(graph.nodes) == 4
        assert graph.get_dependencies("d") == ["b", "c"]
        assert graph.get_roots() == ["a"]

        executor.close()

    def test_resolve_input_mapping(self, mock_llm_client, schema_setup):
        """Test JSONPath resolution in input mapping."""
        executor = UniversalWorkflowExecutor(
            llm_client=mock_llm_client,
            schema_manager=schema_setup
        )

        context = ExecutionContext(
            workflow_input={"text": "hello", "level": 3},
            results={"step_1": {"entities": ["a", "b"]}}
        )

        mapping = {
            "input_text": "$.workflow_input.text",
            "prev_entities": "$.results.step_1.entities"
        }

        logger = StructuredLogger()
        result = executor._resolve_input_mapping(mapping, context, logger)

        assert result["input_text"] == "hello"
        assert result["prev_entities"] == ["a", "b"]

        executor.close()

    def test_check_condition_simple(self, mock_llm_client, schema_setup):
        """Test simple condition evaluation."""
        executor = UniversalWorkflowExecutor(
            llm_client=mock_llm_client,
            schema_manager=schema_setup
        )

        context = ExecutionContext(
            workflow_input={"run_optional": True, "level": 5}
        )
        logger = StructuredLogger()

        # Condition met
        subtask_yes = {
            "subtask_id": "test",
            "condition": {
                "all": [
                    {"field": "$.workflow_input.run_optional", "operator": "eq", "value": True}
                ]
            }
        }
        assert executor._check_condition(subtask_yes, context, logger) is True

        # Condition not met
        subtask_no = {
            "subtask_id": "test",
            "condition": {
                "all": [
                    {"field": "$.workflow_input.level", "operator": "gt", "value": 10}
                ]
            }
        }
        assert executor._check_condition(subtask_no, context, logger) is False

        executor.close()

    def test_execute_simple_workflow(self, mock_llm_client, schema_setup):
        """Test executing a simple workflow."""
        # Setup mock LLM response
        mock_response = Mock()
        mock_response.choices = [Mock()]
        mock_response.choices[0].message = Mock()
        mock_response.choices[0].message.content = json.dumps({
            "output": "processed result"
        })
        mock_response.usage = Mock()
        mock_response.usage.total_tokens = 100

        mock_llm_client.chat.completions.create = Mock(return_value=mock_response)

        executor = UniversalWorkflowExecutor(
            llm_client=mock_llm_client,
            schema_manager=schema_setup
        )

        workflow = {
            "workflow_id": "simple-test",
            "name": "Simple Test",
            "version": "1.0.0",
            "execution_mode": "sequential",
            "subtasks": [
                {
                    "subtask_id": "step_1",
                    "name": "Step 1",
                    "component": {
                        "component_name": "test_component",
                        "component_type": "custom",
                        "input_schema": {
                            "$schema": "http://json-schema.org/draft-07/schema#",
                            "type": "object",
                            "properties": {"text": {"type": "string"}}
                        },
                        "output_schema": {
                            "$schema": "http://json-schema.org/draft-07/schema#",
                            "type": "object",
                            "properties": {"output": {"type": "string"}}
                        },
                        "system_prompt": "Process the input text."
                    },
                    "input_mapping": {"text": "$.workflow_input.text"},
                    "is_final": True
                }
            ],
            "global_config": {
                "token_budget": 5000,
                "total_timeout_ms": 60000
            }
        }

        input_data = {"text": "hello world"}

        result = executor.execute(workflow, input_data)

        assert result.status == ExecutionStatus.SUCCESS
        assert result.workflow_id == "simple-test"
        assert "step_1" in result.subtask_results

        executor.close()

    def test_execute_with_dependencies(self, mock_llm_client, schema_setup):
        """Test executing workflow with dependencies."""
        call_count = [0]

        def create_response():
            call_count[0] += 1
            mock_response = Mock()
            mock_response.choices = [Mock()]
            mock_response.choices[0].message = Mock()
            mock_response.choices[0].message.content = json.dumps({
                "result": f"output_{call_count[0]}"
            })
            mock_response.usage = Mock()
            mock_response.usage.total_tokens = 50
            return mock_response

        mock_llm_client.chat.completions.create = Mock(side_effect=lambda **_: create_response())

        executor = UniversalWorkflowExecutor(
            llm_client=mock_llm_client,
            schema_manager=schema_setup
        )

        workflow = {
            "workflow_id": "deps-test",
            "name": "Dependencies Test",
            "version": "1.0.0",
            "execution_mode": "dag",
            "subtasks": [
                {
                    "subtask_id": "step_1",
                    "name": "Step 1",
                    "component": {
                        "component_name": "step1",
                        "component_type": "custom",
                        "input_schema": {"type": "object"},
                        "output_schema": {"type": "object", "properties": {"result": {"type": "string"}}},
                        "system_prompt": "Step 1"
                    }
                },
                {
                    "subtask_id": "step_2",
                    "name": "Step 2",
                    "depends_on": ["step_1"],
                    "component": {
                        "component_name": "step2",
                        "component_type": "custom",
                        "input_schema": {"type": "object"},
                        "output_schema": {"type": "object", "properties": {"result": {"type": "string"}}},
                        "system_prompt": "Step 2"
                    },
                    "input_mapping": {"prev": "$.results.step_1.result"},
                    "is_final": True
                }
            ],
            "global_config": {"token_budget": 5000}
        }

        result = executor.execute(workflow, {})

        assert result.status == ExecutionStatus.SUCCESS
        assert "step_1" in result.subtask_results
        assert "step_2" in result.subtask_results

        executor.close()

    def test_token_budget_tracking(self, mock_llm_client, schema_setup):
        """Test that token usage is tracked."""
        mock_response = Mock()
        mock_response.choices = [Mock()]
        mock_response.choices[0].message = Mock()
        mock_response.choices[0].message.content = json.dumps({"result": "ok"})
        mock_response.usage = Mock()
        mock_response.usage.total_tokens = 500

        mock_llm_client.chat.completions.create = Mock(return_value=mock_response)

        executor = UniversalWorkflowExecutor(
            llm_client=mock_llm_client,
            schema_manager=schema_setup
        )

        workflow = {
            "workflow_id": "token-test",
            "name": "Token Test",
            "version": "1.0.0",
            "subtasks": [
                {
                    "subtask_id": "step_1",
                    "name": "Step 1",
                    "component": {
                        "component_name": "test",
                        "component_type": "custom",
                        "input_schema": {"type": "object"},
                        "output_schema": {"type": "object"},
                        "system_prompt": "Test"
                    },
                    "is_final": True
                }
            ],
            "global_config": {"token_budget": 10000}
        }

        result = executor.execute(workflow, {})

        assert result.total_tokens_used > 0

        executor.close()

    def test_result_aggregation_merge(self, mock_llm_client, schema_setup):
        """Test merge aggregation strategy."""
        executor = UniversalWorkflowExecutor(
            llm_client=mock_llm_client,
            schema_manager=schema_setup
        )

        results = [
            {"a": 1, "b": 2},
            {"c": 3, "b": 4}  # b should be overwritten
        ]

        aggregated = executor._aggregate_recursive_results(
            results,
            {"strategy": "merge"}
        )

        assert aggregated["a"] == 1
        assert aggregated["b"] == 4  # Last value wins
        assert aggregated["c"] == 3

        executor.close()

    def test_result_aggregation_concat(self, mock_llm_client, schema_setup):
        """Test concat aggregation strategy."""
        executor = UniversalWorkflowExecutor(
            llm_client=mock_llm_client,
            schema_manager=schema_setup
        )

        results = [
            ["a", "b"],
            ["c", "d"]
        ]

        aggregated = executor._aggregate_recursive_results(
            results,
            {"strategy": "concat"}
        )

        assert aggregated == ["a", "b", "c", "d"]

        executor.close()

    def test_condition_operators(self, mock_llm_client, schema_setup):
        """Test all condition operators."""
        executor = UniversalWorkflowExecutor(
            llm_client=mock_llm_client,
            schema_manager=schema_setup
        )

        context = ExecutionContext(
            workflow_input={"num": 5, "list": [1, 2, 3], "text": "hello"}
        )
        logger = StructuredLogger()

        test_cases = [
            ({"field": "$.workflow_input.num", "operator": "eq", "value": 5}, True),
            ({"field": "$.workflow_input.num", "operator": "ne", "value": 3}, True),
            ({"field": "$.workflow_input.num", "operator": "gt", "value": 3}, True),
            ({"field": "$.workflow_input.num", "operator": "gte", "value": 5}, True),
            ({"field": "$.workflow_input.num", "operator": "lt", "value": 10}, True),
            ({"field": "$.workflow_input.num", "operator": "lte", "value": 5}, True),
            ({"field": "$.workflow_input.num", "operator": "in", "value": [3, 5, 7]}, True),
            ({"field": "$.workflow_input.num", "operator": "not_in", "value": [1, 2]}, True),
            ({"field": "$.workflow_input.num", "operator": "exists", "value": None}, True),
            ({"field": "$.workflow_input.missing", "operator": "not_exists", "value": None}, True),
            ({"field": "$.workflow_input.text", "operator": "contains", "value": "ell"}, True),
        ]

        for condition, expected in test_cases:
            result = executor._evaluate_condition(condition, context, logger)
            assert result == expected, f"Failed for condition: {condition}"

        executor.close()

    def test_workflow_error_handling(self, mock_llm_client, schema_setup):
        """Test error handling in workflow execution."""
        # Make LLM always fail
        mock_llm_client.chat.completions.create = Mock(
            side_effect=Exception("LLM Error")
        )

        executor = UniversalWorkflowExecutor(
            llm_client=mock_llm_client,
            schema_manager=schema_setup
        )

        workflow = {
            "workflow_id": "error-test",
            "name": "Error Test",
            "version": "1.0.0",
            "subtasks": [
                {
                    "subtask_id": "step_1",
                    "name": "Step 1",
                    "component": {
                        "component_name": "test",
                        "component_type": "custom",
                        "input_schema": {"type": "object"},
                        "output_schema": {"type": "object"},
                        "system_prompt": "Test"
                    }
                }
            ],
            "global_config": {"default_retry_config": {"max_attempts": 1}}
        }

        result = executor.execute(workflow, {})

        assert result.status == ExecutionStatus.FAILED
        assert result.error is not None

        executor.close()

    def test_workflow_result_to_dict(self):
        """Test WorkflowResult serialization."""
        result = WorkflowResult(
            execution_id="exec-1",
            workflow_id="wf-1",
            status=ExecutionStatus.SUCCESS,
            output={"data": "value"},
            total_tokens_used=500,
            execution_time_ms=1000,
            started_at=datetime(2024, 1, 1, 12, 0, 0),
            completed_at=datetime(2024, 1, 1, 12, 0, 1)
        )

        d = result.to_dict()

        assert d["execution_id"] == "exec-1"
        assert d["status"] == "success"
        assert d["output"] == {"data": "value"}
        assert d["metadata"]["total_tokens_used"] == 500


class TestDeepMerge:
    """Test deep merge utility."""

    def test_simple_merge(self):
        """Test simple object merge."""
        executor = UniversalWorkflowExecutor.__new__(UniversalWorkflowExecutor)

        base = {"a": 1, "b": 2}
        overlay = {"b": 3, "c": 4}

        result = executor._deep_merge(base, overlay)

        assert result == {"a": 1, "b": 3, "c": 4}

    def test_nested_merge(self):
        """Test nested object merge."""
        executor = UniversalWorkflowExecutor.__new__(UniversalWorkflowExecutor)

        base = {"outer": {"a": 1, "b": 2}}
        overlay = {"outer": {"b": 3, "c": 4}}

        result = executor._deep_merge(base, overlay)

        assert result == {"outer": {"a": 1, "b": 3, "c": 4}}
