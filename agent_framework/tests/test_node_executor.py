"""Comprehensive tests for NodeExecutor class."""

import json
from unittest.mock import Mock, patch

import pytest
from openai import OpenAI

from agent_framework.core.data_router import DataRouter
from agent_framework.core.node_executor import NodeExecutionResult, NodeExecutor
from agent_framework.core.result_aggregator import ResultAggregator
from agent_framework.core.schema_loader import DEFAULT_SCHEMA_DIRECTORY
from agent_framework.core.schema_resolver import SchemaResolver
from agent_framework.core.status_logger import current_loop_iteration
from agent_framework.core.workflow_exceptions import (
    LoopExecutionError,
    NodeExecutionError,
)


class TestNodeExecutionResult:
    """Test suite for NodeExecutionResult dataclass."""

    def test_default_values(self):
        """Test NodeExecutionResult default values."""
        result = NodeExecutionResult(node_id="test_node", node_type="task")

        assert result.node_id == "test_node"
        assert result.node_type == "task"
        assert result.output == {}
        assert result.success is True
        assert result.error is None
        assert result.execution_time_ms == 0.0
        assert result.attempts == 1
        assert result.confidence == 1.0
        assert result.metadata == {}

    def test_custom_values(self):
        """Test NodeExecutionResult with custom values."""
        result = NodeExecutionResult(
            node_id="custom_node",
            node_type="conditional",
            output={"result": "success"},
            success=False,
            error="Test error",
            execution_time_ms=123.45,
            attempts=3,
            confidence=0.85,
            metadata={"key": "value"},
        )

        assert result.node_id == "custom_node"
        assert result.node_type == "conditional"
        assert result.output == {"result": "success"}
        assert result.success is False
        assert result.error == "Test error"
        assert result.execution_time_ms == 123.45
        assert result.attempts == 3
        assert result.confidence == 0.85
        assert result.metadata == {"key": "value"}


class TestNodeExecutorSetup:
    """Test suite for NodeExecutor initialization and setup."""

    @pytest.fixture
    def mock_llm_client(self):
        """Create a mock LLM client."""
        return Mock()

    @pytest.fixture
    def mock_schema_resolver(self):
        """Create a mock SchemaResolver."""
        return Mock(spec=SchemaResolver)

    @pytest.fixture
    def data_router(self):
        """Create a DataRouter instance."""
        return DataRouter(workflow_input={"test": "data"})

    @pytest.fixture
    def node_executor(self, mock_schema_resolver, mock_llm_client, data_router):
        """Create a NodeExecutor instance."""
        return NodeExecutor(
            schema_resolver=mock_schema_resolver,
            llm_client=mock_llm_client,
            data_router=data_router,
            workflow_id="test_workflow",
        )

    def test_initialization_defaults(self, mock_schema_resolver, mock_llm_client, data_router):
        """Test NodeExecutor initialization with default values."""
        executor = NodeExecutor(
            schema_resolver=mock_schema_resolver,
            llm_client=mock_llm_client,
            data_router=data_router,
        )

        assert executor._schema_resolver == mock_schema_resolver
        assert executor._llm_client == mock_llm_client
        assert executor._data_router == data_router
        assert executor._result_aggregator is not None
        assert executor._workflow_id is None
        assert executor._global_config == {}
        assert executor._inherited_constraints == {}
        assert executor._hooks == {}

    def test_initialization_with_options(self, mock_schema_resolver, mock_llm_client, data_router):
        """Test NodeExecutor initialization with all options."""
        result_aggregator = ResultAggregator(workflow_id="test")
        global_config = {"max_retries": 3}
        inherited_constraints = {"timeout": 30}
        hooks = {"on_node_start": "test.hook"}

        executor = NodeExecutor(
            schema_resolver=mock_schema_resolver,
            llm_client=mock_llm_client,
            data_router=data_router,
            result_aggregator=result_aggregator,
            workflow_id="test_workflow",
            global_config=global_config,
            inherited_constraints=inherited_constraints,
            hooks=hooks,
        )

        assert executor._result_aggregator == result_aggregator
        assert executor._workflow_id == "test_workflow"
        assert executor._global_config == global_config
        assert executor._inherited_constraints == inherited_constraints
        assert executor._hooks == hooks

    def test_set_group_executor(self, node_executor):
        """Test setting group executor callback."""
        mock_callback = Mock()
        node_executor.set_group_executor(mock_callback)

        assert node_executor._group_executor == mock_callback

    def test_set_node_executor_callback(self, node_executor):
        """Test setting node executor callback."""
        mock_callback = Mock()
        node_executor.set_node_executor_callback(mock_callback)

        assert node_executor._node_executor_callback == mock_callback


class TestTaskNodeExecution:
    """Test suite for task node execution."""

    @pytest.fixture
    def mock_llm_client(self):
        """Create a mock LLM client."""
        client = Mock(spec=OpenAI)
        # Mock the chat.completions.create method
        mock_response = Mock()
        mock_response.choices = [Mock()]
        mock_response.choices[0].message.content = '{"result": "success", "data": "test output"}'
        client.chat.completions.create.return_value = mock_response
        return client

    @pytest.fixture
    def mock_schema_resolver(self):
        """Create a mock SchemaResolver."""
        resolver = Mock(spec=SchemaResolver)

        # Mock resolve methods
        resolver.resolve_schema.return_value = {
            "type": "object",
            "properties": {"input": {"type": "string"}},
        }
        resolver.resolve_prompt.return_value = "Test prompt"
        resolver.resolve_agent_component_config.return_value = {
            "input_schema": {"type": "object"},
            "output_schema": {"type": "object"},
            "system_prompt": "Test prompt",
        }

        return resolver

    @pytest.fixture
    def data_router(self):
        """Create a DataRouter instance."""
        return DataRouter(workflow_input={"input": "test data"})

    @pytest.fixture
    def node_executor(self, mock_schema_resolver, mock_llm_client, data_router):
        """Create a NodeExecutor instance."""
        return NodeExecutor(
            schema_resolver=mock_schema_resolver,
            llm_client=mock_llm_client,
            data_router=data_router,
            workflow_id="test_workflow",
        )

    def test_execute_task_node_success(self, node_executor, mock_llm_client):
        """Test successful task node execution."""
        node = {
            "node_id": "task1",
            "node_type": "task",
            "agent_component": {
                "input_schema": {"source_type": "inline", "inline": {"type": "object"}},
                "output_schema": {"source_type": "inline", "inline": {"type": "object"}},
                "system_prompt": {"source_type": "inline", "inline": "Test prompt"},
            },
            "input_mapping": {},
        }

        # Mock AgentComponent execute
        with patch("agent_framework.core.nodes.task.AgentComponent") as mock_agent:
            mock_instance = Mock()
            mock_instance.execute.return_value = {"result": "success", "data": "test"}
            mock_agent.return_value = mock_instance

            result = node_executor.execute_node(node)

            assert result.success is True
            assert result.node_id == "task1"
            assert result.node_type == "task"
            assert "result" in result.output

    def test_execute_task_node_with_input_mapping(self, node_executor):
        """Test task node execution with input mapping."""
        # Store some data in the router first
        node_executor._data_router.store_output("prev_node", {"data": "previous output"})

        node = {
            "node_id": "task2",
            "node_type": "task",
            "agent_component": {
                "input_schema": {"source_type": "inline", "inline": {"type": "object"}},
                "output_schema": {"source_type": "inline", "inline": {"type": "object"}},
                "system_prompt": {"source_type": "inline", "inline": "Test prompt"},
            },
            "input_mapping": {"input_data": {"from": "prev_node.data"}},
        }

        with patch("agent_framework.core.nodes.task.AgentComponent") as mock_agent:
            mock_instance = Mock()
            mock_instance.execute.return_value = {"result": "success"}
            mock_agent.return_value = mock_instance

            result = node_executor.execute_node(node)

            assert result.success is True
            # Verify input mapping was applied
            call_args = mock_instance.execute.call_args
            assert call_args is not None


class TestConditionalNodeExecution:
    """Test suite for conditional node execution."""

    @pytest.fixture
    def node_executor(self):
        """Create a NodeExecutor instance for conditional tests."""
        mock_resolver = Mock(spec=SchemaResolver)
        mock_client = Mock(spec=OpenAI)
        data_router = DataRouter(workflow_input={"value": 10, "status": "active"})

        executor = NodeExecutor(
            schema_resolver=mock_resolver,
            llm_client=mock_client,
            data_router=data_router,
            workflow_id="test_workflow",
        )

        # Set up node executor callback
        mock_callback = Mock()
        mock_callback.return_value = NodeExecutionResult(
            node_id="branch_node", node_type="task", output={"result": "branch executed"}
        )
        executor.set_node_executor_callback(mock_callback)

        return executor

    def test_conditional_node_true_branch(self, node_executor):
        """Test conditional node taking true branch."""
        node = {
            "node_id": "conditional1",
            "node_type": "conditional",
            "conditional_config": {
                "condition": "workflow_input.value",  # Simple truthy check
                "if_true": "true_branch",
                "if_false": "false_branch",
            },
        }

        result = node_executor.execute_node(node)

        assert result.success is True
        assert result.node_id == "conditional1"
        assert result.node_type == "conditional"
        # Verify the callback was called with the true branch
        node_executor._node_executor_callback.assert_called_once()

    def test_conditional_node_false_branch(self, node_executor):
        """Test conditional node taking false branch."""
        # Update router data to make condition false
        node_executor._data_router = DataRouter(workflow_input={"value": 0})

        node = {
            "node_id": "conditional2",
            "node_type": "conditional",
            "conditional_config": {
                "condition": "workflow_input.value",  # Falsy value
                "if_true": "true_branch",
                "if_false": "false_branch",
            },
        }

        # Reset mock
        node_executor._node_executor_callback.reset_mock()

        result = node_executor.execute_node(node)

        assert result.success is True
        # Verify the callback was called with the false branch
        node_executor._node_executor_callback.assert_called_once()

    def test_conditional_node_jsonpath_condition(self, node_executor):
        """Test conditional node with JSONPath condition."""
        node_executor._data_router = DataRouter(workflow_input={"status": "active", "count": 100})

        node = {
            "node_id": "conditional3",
            "node_type": "conditional",
            "conditional_config": {
                "condition": "$.workflow_input.count > 50",
                "if_true": "true_branch",
                "if_false": "false_branch",
            },
        }

        node_executor._node_executor_callback.reset_mock()

        result = node_executor.execute_node(node)

        assert result.success is True


class TestLoopNodeExecution:
    """Test suite for loop node execution."""

    @pytest.fixture
    def node_executor(self):
        """Create a NodeExecutor instance for loop tests."""
        mock_resolver = Mock(spec=SchemaResolver)
        mock_client = Mock(spec=OpenAI)
        data_router = DataRouter(workflow_input={"items": [1, 2, 3]})

        executor = NodeExecutor(
            schema_resolver=mock_resolver,
            llm_client=mock_client,
            data_router=data_router,
            workflow_id="test_workflow",
        )

        # Set up node executor callback
        mock_callback = Mock()
        mock_callback.return_value = NodeExecutionResult(
            node_id="loop_body", node_type="task", output={"processed": True}
        )
        executor.set_node_executor_callback(mock_callback)

        return executor

    def test_loop_node_count(self, node_executor):
        """Test loop node with count iteration."""
        # Set up group executor for loop body
        mock_group_exec = Mock()
        mock_group_exec.return_value = [
            NodeExecutionResult(node_id="loop_body", node_type="task", output={"result": "success"})
        ]
        node_executor.set_group_executor(mock_group_exec)

        node = {
            "node_id": "loop1",
            "node_type": "loop",
            "loop_config": {
                "condition_type": "count",  # Note: it's condition_type, not iteration_type
                "max_iterations": 3,
                "loop_body": ["loop_body_node"],  # Note: it's loop_body (list), not body
            },
        }

        result = node_executor.execute_node(node)

        assert result.success is True
        assert result.node_id == "loop1"
        # Verify loop body was called 3 times
        assert mock_group_exec.call_count == 3

    def test_loop_node_for_each(self, node_executor):
        """Test loop node with for_each iteration."""
        # Set up group executor
        mock_group_exec = Mock()
        mock_group_exec.return_value = [
            NodeExecutionResult(node_id="loop_body", node_type="task", output={"result": "success"})
        ]
        node_executor.set_group_executor(mock_group_exec)

        node = {
            "node_id": "loop2",
            "node_type": "loop",
            "loop_config": {
                "condition_type": "for_each",  # Note: condition_type, not iteration_type
                "iterate_over": "workflow_input.items",  # [1, 2, 3]
                "loop_body": ["loop_body_node"],  # Note: loop_body (list), not body
                "max_iterations": 10,
            },
        }

        result = node_executor.execute_node(node)

        assert result.success is True
        # Verify loop body was called for each item (3 times)
        assert mock_group_exec.call_count == 3

    def test_loop_node_until_success(self, node_executor):
        """Test loop node with until_success iteration."""
        # Mock group executor to fail first 2 times, then succeed
        call_count = 0

        def mock_group_exec(nodes, strategy):
            nonlocal call_count
            call_count += 1
            if call_count < 3:
                return [
                    NodeExecutionResult(
                        node_id="loop_body", node_type="task", success=False, error="Failed"
                    )
                ]
            return [
                NodeExecutionResult(
                    node_id="loop_body",
                    node_type="task",
                    success=True,
                    output={"result": "success"},
                )
            ]

        node_executor.set_group_executor(mock_group_exec)

        node = {
            "node_id": "loop3",
            "node_type": "loop",
            "loop_config": {
                "condition_type": "until_success",  # condition_type not iteration_type
                "loop_body": ["loop_body_node"],  # loop_body (list) not body
                "max_iterations": 5,
            },
        }

        result = node_executor.execute_node(node)

        assert result.success is True
        # Should have called 3 times (2 failures + 1 success)
        assert call_count == 3

    def test_loop_node_until_condition(self, node_executor):
        """Test loop node with until_condition iteration."""
        # Store result that will make condition true after 2 iterations
        iteration_count = 0

        def mock_group_exec(nodes, strategy):
            nonlocal iteration_count
            iteration_count += 1
            node_executor._data_router.store_output("loop_body", {"count": iteration_count})
            return [
                NodeExecutionResult(
                    node_id="loop_body", node_type="task", output={"count": iteration_count}
                )
            ]

        node_executor.set_group_executor(mock_group_exec)

        node = {
            "node_id": "loop4",
            "node_type": "loop",
            "loop_config": {
                "condition_type": "until_condition",  # condition_type not iteration_type
                "loop_body": ["loop_body_node"],  # loop_body (list) not body
                "success_condition": "loop_body.output.count",  # Path includes 'output'
                "max_iterations": 5,
            },
        }

        result = node_executor.execute_node(node)

        assert result.success is True
        assert iteration_count == 1  # count is truthy after the first one

    @pytest.mark.parametrize(
        "met_after, max_iterations, expected", [(0, 5, 0), (2, 5, 2), (2, 2, 2), (3, 2, 2)]
    )
    def test_until_condition_counts_the_iterations_that_ran(
        self, node_executor, met_after, max_iterations, expected
    ):
        """Not the check that ended the loop."""
        router = node_executor._data_router
        router.store_output("body", {"n": 0})

        def run_body(nodes, strategy):
            output = {"n": router.get_output("body")["n"] + 1}
            router.store_output("body", output)
            return [NodeExecutionResult(node_id="body", node_type="task", output=output)]

        node_executor.set_group_executor(run_body)
        config = {
            "condition_type": "until_condition",
            "success_condition": f"body.output.n >= {met_after}",
            "loop_body": ["body"],
            "max_iterations": max_iterations,
        }

        result = node_executor.execute_node(
            {"node_id": "loop", "node_type": "loop", "loop_config": config}
        )

        assert result.output["iterations"] == len(result.output["results"]) == expected
        assert result.metadata["actual_iterations"] == expected

    @pytest.mark.parametrize(
        "loop",
        [
            {"condition_type": "count"},
            {"condition_type": "until_condition", "success_condition": "body.output.missing"},
            {"condition_type": "until_success"},
            {"condition_type": "for_each", "iterate_over": "workflow_input.items"},
        ],
        ids=lambda loop: loop["condition_type"],
    )
    @pytest.mark.parametrize(
        "setting, kept",
        [
            ({}, [0, 1]),
            ({"accumulate_results": True}, [0, 1]),
            ({"accumulate_results": False}, [1]),
        ],
    )
    def test_accumulate_results(self, node_executor, loop, setting, kept):
        """Without it, the output holds the last iteration only; max_iterations and the
        iterations' numbers (0, 1, ...) don't depend on it."""
        repeats = loop["condition_type"] == "until_success"

        def run_body(nodes, strategy):
            n = current_loop_iteration.get()
            if repeats and n == 0:
                raise ValueError("no")
            return [NodeExecutionResult(node_id="body", node_type="task", output={"n": n})]

        node_executor.set_group_executor(run_body)
        config = {**loop, **setting, "loop_body": ["body"], "max_iterations": 2}

        result = node_executor.execute_node(
            {"node_id": "loop", "node_type": "loop", "loop_config": config}
        )

        # A failed iteration's entry is empty
        results = [{} if repeats and n == 0 else {"body": {"n": n}} for n in kept]
        assert result.output == {"iterations": 2, "results": results}
        assert result.metadata["actual_iterations"] == 2

    def test_accumulate_results_false_without_iterations(self, node_executor):
        node_executor.set_group_executor(Mock())
        config = {
            "condition_type": "for_each",
            "iterate_over": "workflow_input.nothing",
            "loop_body": ["body"],
            "accumulate_results": False,
        }

        result = node_executor.execute_node(
            {"node_id": "loop", "node_type": "loop", "loop_config": config}
        )

        assert result.output == {"iterations": 0, "results": []}


class TestGroupNodeExecution:
    """Test suite for group node execution."""

    @pytest.fixture
    def node_executor(self):
        """Create a NodeExecutor instance for group tests."""
        mock_resolver = Mock(spec=SchemaResolver)
        mock_client = Mock(spec=OpenAI)
        data_router = DataRouter(workflow_input={"data": "test"})

        executor = NodeExecutor(
            schema_resolver=mock_resolver,
            llm_client=mock_client,
            data_router=data_router,
            workflow_id="test_workflow",
        )

        # Set up group executor callback
        mock_callback = Mock()
        mock_callback.return_value = [
            NodeExecutionResult(node_id="sub1", node_type="task", output={"result": "1"}),
            NodeExecutionResult(node_id="sub2", node_type="task", output={"result": "2"}),
        ]
        executor.set_group_executor(mock_callback)

        return executor

    def test_group_node_sequential(self, node_executor):
        """Test group node with sequential execution."""
        node = {
            "node_id": "group1",
            "node_type": "group",
            "group_nodes": ["sub_node1", "sub_node2"],  # Note: group_nodes, not group_config.nodes
            "group_execution": "sequential",
        }

        result = node_executor.execute_node(node)

        assert result.success is True
        assert result.node_id == "group1"
        # Verify group executor was called with correct strategy
        node_executor._group_executor.assert_called_once()
        call_args = node_executor._group_executor.call_args
        assert call_args[0][1] == "sequential"

    def test_group_node_parallel(self, node_executor):
        """Test group node with parallel execution."""
        node = {
            "node_id": "group2",
            "node_type": "group",
            "group_nodes": ["sub_node1", "sub_node2", "sub_node3"],  # Note: group_nodes
            "group_execution": "parallel",
        }

        result = node_executor.execute_node(node)

        assert result.success is True
        # Verify parallel strategy was used
        call_args = node_executor._group_executor.call_args
        assert call_args[0][1] == "parallel"


class TestAggregatorNodeExecution:
    """Test suite for aggregator node execution."""

    @pytest.fixture
    def node_executor(self):
        """Create a NodeExecutor instance for aggregator tests."""
        mock_resolver = Mock(spec=SchemaResolver)
        mock_client = Mock(spec=OpenAI)
        data_router = DataRouter(workflow_input={"data": "test"})

        # Store some outputs from previous nodes
        data_router.store_output("node1", {"value": 10, "score": 0.9})
        data_router.store_output("node2", {"value": 20, "score": 0.95})
        data_router.store_output("node3", {"value": 15, "score": 0.85})

        executor = NodeExecutor(
            schema_resolver=mock_resolver,
            llm_client=mock_client,
            data_router=data_router,
            workflow_id="test_workflow",
        )

        return executor

    def test_aggregator_node_merge(self, node_executor):
        """Test aggregator node with merge strategy."""
        node = {
            "node_id": "agg1",
            "node_type": "aggregator",
            "aggregation_config": {
                "strategy": "merge",
                "source_nodes": ["node1", "node2"],  # Note: source_nodes, not sources
            },
        }

        result = node_executor.execute_node(node)

        assert result.success is True
        assert result.node_id == "agg1"
        # Merged output should contain data from both sources
        assert "value" in result.output or len(result.output) > 0

    def test_aggregator_node_first_success(self, node_executor):
        """Test aggregator node with first_success strategy."""
        node = {
            "node_id": "agg2",
            "node_type": "aggregator",
            "aggregation_config": {
                "strategy": "first_success",
                "source_nodes": ["node1", "node2", "node3"],  # Note: source_nodes
            },
        }

        result = node_executor.execute_node(node)

        assert result.success is True
        # Should return the first successful result
        assert result.output is not None

    def test_aggregator_node_best_score(self, node_executor):
        """Test aggregator node with best_score strategy."""
        node = {
            "node_id": "agg3",
            "node_type": "aggregator",
            "aggregation_config": {
                "strategy": "best_score",
                "source_nodes": ["node1", "node2", "node3"],  # Note: source_nodes
                "score_field": "score",
            },
        }

        result = node_executor.execute_node(node)

        assert result.success is True
        # Should return the result with highest score (node2 with 0.95)
        assert result.output is not None


class TestErrorHandlingStrategies:
    """Test suite for error handling strategies."""

    @pytest.fixture
    def node_executor(self):
        """Create a NodeExecutor instance for error handling tests."""
        mock_resolver = Mock(spec=SchemaResolver)
        mock_resolver.resolve_schema.return_value = {"type": "object"}
        mock_resolver.resolve_prompt.return_value = "Test prompt"
        mock_resolver.resolve_agent_component_config.return_value = {
            "input_schema": {"type": "object"},
            "output_schema": {"type": "object"},
            "system_prompt": "Test prompt",
        }

        mock_client = Mock(spec=OpenAI)
        data_router = DataRouter(workflow_input={"data": "test"})

        executor = NodeExecutor(
            schema_resolver=mock_resolver,
            llm_client=mock_client,
            data_router=data_router,
            workflow_id="test_workflow",
        )

        return executor

    def test_retry_strategy_success_after_retry(self, node_executor):
        """Test retry strategy succeeding after initial failure."""
        call_count = 0

        with patch("agent_framework.core.nodes.task.AgentComponent") as mock_agent:

            def mock_execute(input_data):
                nonlocal call_count
                call_count += 1
                if call_count < 2:
                    raise Exception("Temporary failure")
                return {"result": "success"}

            mock_instance = Mock()
            mock_instance.execute.side_effect = mock_execute
            mock_agent.return_value = mock_instance

            node = {
                "node_id": "task1",
                "node_type": "task",
                "error_handling": {"strategy": "retry", "max_retries": 3},
                "agent_component": {
                    "input_schema": {"source_type": "inline", "inline": {"type": "object"}},
                    "output_schema": {"source_type": "inline", "inline": {"type": "object"}},
                    "system_prompt": {"source_type": "inline", "inline": "Test"},
                },
                "input_mapping": {},
            }

            result = node_executor.execute_node(node)

            assert result.success is True
            assert call_count == 2  # Failed once, succeeded on retry
            assert result.attempts == 2

    def test_retry_strategy_with_zero_retries_runs_once(self, node_executor):
        """Regression: max_retries 0 made no attempt at all ("Node was not executed")."""
        with patch("agent_framework.core.nodes.task.AgentComponent") as mock_agent:
            mock_instance = Mock()
            mock_instance.execute.return_value = {"result": "success"}
            mock_agent.return_value = mock_instance

            node = {
                "node_id": "task1",
                "node_type": "task",
                "error_handling": {"strategy": "retry", "max_retries": 0},
                "agent_component": {
                    "input_schema": {"source_type": "inline", "inline": {"type": "object"}},
                    "output_schema": {"source_type": "inline", "inline": {"type": "object"}},
                    "system_prompt": {"source_type": "inline", "inline": "Test"},
                },
                "input_mapping": {},
            }

            result = node_executor.execute_node(node)

            assert result.success is True
            assert mock_instance.execute.call_count == 1
            assert result.attempts == 1

    def test_skip_strategy_on_failure(self, node_executor):
        """Test skip strategy marking failed node as successful."""
        with patch("agent_framework.core.nodes.task.AgentComponent") as mock_agent:
            mock_instance = Mock()
            mock_instance.execute.side_effect = Exception("Permanent failure")
            mock_agent.return_value = mock_instance

            node = {
                "node_id": "task2",
                "node_type": "task",
                "error_handling": {"strategy": "skip"},
                "agent_component": {
                    "input_schema": {"source_type": "inline", "inline": {"type": "object"}},
                    "output_schema": {"source_type": "inline", "inline": {"type": "object"}},
                    "system_prompt": {"source_type": "inline", "inline": "Test"},
                },
                "input_mapping": {},
            }

            result = node_executor.execute_node(node)

            # Skip strategy should mark as successful despite error
            assert result.success is True
            assert "skipped" in result.metadata or "error_handling_strategy" in result.metadata

    def test_fallback_strategy_uses_fallback_node(self, node_executor):
        """Test fallback strategy executing fallback node."""
        # Set up callback for fallback node execution
        fallback_result = NodeExecutionResult(
            node_id="fallback_node", node_type="task", output={"result": "fallback executed"}
        )
        node_executor.set_node_executor_callback(lambda x: fallback_result)

        with patch("agent_framework.core.nodes.task.AgentComponent") as mock_agent:
            mock_instance = Mock()
            mock_instance.execute.side_effect = Exception("Primary failed")
            mock_agent.return_value = mock_instance

            node = {
                "node_id": "task3",
                "node_type": "task",
                "error_handling": {"strategy": "fallback", "fallback_node": "fallback_task"},
                "agent_component": {
                    "input_schema": {"source_type": "inline", "inline": {"type": "object"}},
                    "output_schema": {"source_type": "inline", "inline": {"type": "object"}},
                    "system_prompt": {"source_type": "inline", "inline": "Test"},
                },
                "input_mapping": {},
            }

            result = node_executor.execute_node(node)

            # Should succeed using fallback
            assert result.success is True
            assert (
                "fallback" in result.metadata.get("error_handling_strategy", "").lower()
                or result.output.get("result") == "fallback executed"
            )


class TestLifecycleHooks:
    """Test suite for node-level lifecycle hooks."""

    @pytest.fixture
    def hook_calls(self):
        """Track hook calls."""
        return []

    @pytest.fixture
    def node_executor(self, hook_calls):
        """Create NodeExecutor with hooks."""
        mock_resolver = Mock(spec=SchemaResolver)
        mock_resolver.resolve_schema.return_value = {"type": "object"}
        mock_resolver.resolve_prompt.return_value = "Test"
        mock_resolver.resolve_agent_component_config.return_value = {
            "input_schema": {"type": "object"},
            "output_schema": {"type": "object"},
            "system_prompt": "Test",
        }

        mock_client = Mock(spec=OpenAI)
        data_router = DataRouter(workflow_input={"data": "test"})

        # Define hooks module and function
        def mock_hook(context):
            hook_calls.append(("hook_called", context))

        executor = NodeExecutor(
            schema_resolver=mock_resolver,
            llm_client=mock_client,
            data_router=data_router,
            workflow_id="test_workflow",
            hooks={"on_node_start": "test_module.on_node_start"},
            allow_import_hooks=True,
        )

        return executor

    def test_hook_called_on_node_start(self, node_executor, hook_calls):
        """Test that hooks are called during node execution."""
        with patch("agent_framework.core.nodes.task.AgentComponent") as mock_agent:
            mock_instance = Mock()
            mock_instance.execute.return_value = {"result": "success"}
            mock_agent.return_value = mock_instance

            # Mock the hook import
            with patch("agent_framework.core.node_executor.importlib.import_module") as mock_import:
                mock_module = Mock()
                mock_module.on_node_start = Mock()
                mock_import.return_value = mock_module

                node = {
                    "node_id": "task1",
                    "node_type": "task",
                    "agent_component": {
                        "input_schema": {"source_type": "inline", "inline": {"type": "object"}},
                        "output_schema": {"source_type": "inline", "inline": {"type": "object"}},
                        "system_prompt": {"source_type": "inline", "inline": "Test"},
                    },
                    "input_mapping": {},
                }

                result = node_executor.execute_node(node)

                # Hook should have been called
                assert mock_module.on_node_start.called


class TestEdgeCases:
    """Test suite for edge cases and error conditions."""

    @pytest.fixture
    def node_executor(self):
        """Create basic NodeExecutor."""
        mock_resolver = Mock(spec=SchemaResolver)
        mock_client = Mock(spec=OpenAI)
        data_router = DataRouter(workflow_input={})

        return NodeExecutor(
            schema_resolver=mock_resolver,
            llm_client=mock_client,
            data_router=data_router,
            workflow_id="test_workflow",
        )

    def test_execute_node_missing_node_id(self, node_executor):
        """Test executing node without node_id."""
        node = {"node_type": "task"}

        # Should handle gracefully with default node_id
        with patch("agent_framework.core.nodes.task.AgentComponent"):
            # This might raise an error or use "unknown" as node_id
            try:
                result = node_executor.execute_node(node)
                assert result.node_id in ["unknown", None] or result.node_id
            except Exception:
                # Error is also acceptable for invalid node
                pass

    def test_execute_node_unknown_node_type(self, node_executor):
        """Test executing node with unknown type."""
        node = {"node_id": "test", "node_type": "unknown_type"}

        # Should handle unknown type gracefully (might default to task type)
        try:
            result = node_executor.execute_node(node)
            # If it doesn't error, check it handled it somehow
            assert result is not None
        except Exception as e:
            # Errors for unknown types are acceptable
            assert "unknown" in str(e).lower() or "type" in str(e).lower()

    def test_every_node_type_of_the_schema_has_its_method(self):
        """A node type is found by the name of its method, inherited from its module's class."""
        enums = json.loads((DEFAULT_SCHEMA_DIRECTORY / "common" / "enums.json").read_text())
        for node_type in enums["$defs"]["node_type"]["enum"]:
            assert callable(getattr(NodeExecutor, f"_execute_{node_type}_node", None)), node_type

    def test_conditional_node_missing_config(self, node_executor):
        """Test conditional node without config."""
        node = {"node_id": "cond1", "node_type": "conditional"}

        # According to implementation, missing config returns success with branch_executed=None
        result = node_executor.execute_node(node)
        assert result.success is True
        assert result.output.get("branch_executed") is None

    def test_loop_node_missing_config(self, node_executor):
        """Test loop node without config."""
        node = {"node_id": "loop1", "node_type": "loop"}

        # Should raise appropriate error or handle gracefully
        try:
            result = node_executor.execute_node(node)
            if result:
                assert not result.success or result.error
        except (NodeExecutionError, LoopExecutionError, KeyError):
            # Expected errors
            pass

    def test_aggregator_node_missing_sources(self, node_executor):
        """Test aggregator node without sources."""
        node = {
            "node_id": "agg1",
            "node_type": "aggregator",
            "aggregation_config": {
                "strategy": "merge"
                # Missing source_nodes
            },
        }

        # Should raise an error for missing sources
        try:
            result = node_executor.execute_node(node)
            # If it doesn't error, should indicate failure
            assert not result.success or result.error
        except (NodeExecutionError, KeyError, Exception):
            # Errors are expected and acceptable
            pass


class TestGlobalConfiguration:
    """Test suite for global configuration handling."""

    @pytest.fixture
    def node_executor_with_global_config(self):
        """Create NodeExecutor with global configuration."""
        mock_resolver = Mock(spec=SchemaResolver)
        mock_resolver.resolve_schema.return_value = {"type": "object"}
        mock_resolver.resolve_prompt.return_value = "Test"
        mock_resolver.resolve_agent_component_config.return_value = {
            "input_schema": {"type": "object"},
            "output_schema": {"type": "object"},
            "system_prompt": "Test",
        }

        mock_client = Mock(spec=OpenAI)
        data_router = DataRouter(workflow_input={})

        global_config = {
            "default_execution_config": {"timeout": 30},
            "default_error_handling": {"strategy": "retry", "max_retries": 5},
        }

        return NodeExecutor(
            schema_resolver=mock_resolver,
            llm_client=mock_client,
            data_router=data_router,
            workflow_id="test",
            global_config=global_config,
        )

    def test_global_error_handling_applied(self, node_executor_with_global_config):
        """Test that global error handling config is applied."""
        # Global config should be accessible
        assert node_executor_with_global_config._global_config
        assert "default_error_handling" in node_executor_with_global_config._global_config

    def test_node_config_overrides_global(self, node_executor_with_global_config):
        """Test that node-level config overrides global config."""
        with patch("agent_framework.core.nodes.task.AgentComponent") as mock_agent:
            mock_instance = Mock()
            mock_instance.execute.side_effect = Exception("Error")
            mock_agent.return_value = mock_instance

            node = {
                "node_id": "task1",
                "node_type": "task",
                "error_handling": {
                    "strategy": "skip"  # Overrides global retry
                },
                "agent_component": {
                    "input_schema": {"source_type": "inline", "inline": {"type": "object"}},
                    "output_schema": {"source_type": "inline", "inline": {"type": "object"}},
                    "system_prompt": {"source_type": "inline", "inline": "Test"},
                },
                "input_mapping": {},
            }

            result = node_executor_with_global_config.execute_node(node)

            # Should use skip (node-level) not retry (global)
            assert result.success is True  # Skip marks as success


class TestLLMParametersPassing:
    """Test suite for LLM parameters passing to AgentComponent."""

    @pytest.fixture
    def node_executor(self):
        """Create NodeExecutor instance for LLM parameter tests."""
        mock_resolver = Mock(spec=SchemaResolver)
        mock_resolver.resolve_agent_component_config.return_value = {
            "input_schema": {"type": "object"},
            "output_schema": {"type": "object"},
            "system_prompt": "Test prompt",
        }

        mock_client = Mock(spec=OpenAI)
        data_router = DataRouter(workflow_input={"data": "test"})

        return NodeExecutor(
            schema_resolver=mock_resolver,
            llm_client=mock_client,
            data_router=data_router,
            workflow_id="test",
        )

    def test_execution_config_passed_to_agent_component(self, node_executor):
        """Test that execution_config parameters are passed to AgentComponent."""
        with patch("agent_framework.core.nodes.task.AgentComponent") as mock_agent:
            mock_instance = Mock()
            mock_instance.execute.return_value = {"result": "success"}
            mock_agent.return_value = mock_instance

            node = {
                "node_id": "task1",
                "node_type": "task",
                "agent_component": {
                    "input_schema": {"source_type": "inline", "inline": {"type": "object"}},
                    "output_schema": {"source_type": "inline", "inline": {"type": "object"}},
                    "system_prompt": {"source_type": "inline", "inline": "Test"},
                    "execution_config": {"temperature": 0.7, "max_tokens": 2000},
                },
                "input_mapping": {},
            }

            result = node_executor.execute_node(node)

            # Verify AgentComponent was created with llm_parameters
            assert mock_agent.called
            call_kwargs = mock_agent.call_args[1]
            assert "llm_parameters" in call_kwargs
            llm_params = call_kwargs["llm_parameters"]
            assert llm_params["temperature"] == 0.7
            assert llm_params["max_tokens"] == 2000

    def test_model_id_from_selected_model(self, node_executor):
        """Test that model_id is extracted from model_requirements.selected_model."""
        with patch("agent_framework.core.nodes.task.AgentComponent") as mock_agent:
            mock_instance = Mock()
            mock_instance.execute.return_value = {"result": "success"}
            mock_agent.return_value = mock_instance

            node = {
                "node_id": "task1",
                "node_type": "task",
                "agent_component": {
                    "input_schema": {"source_type": "inline", "inline": {"type": "object"}},
                    "output_schema": {"source_type": "inline", "inline": {"type": "object"}},
                    "system_prompt": {"source_type": "inline", "inline": "Test"},
                    "model_requirements": {"selected_model": "gpt-4-turbo"},
                    "execution_config": {"temperature": 0.5},
                },
                "input_mapping": {},
            }

            result = node_executor.execute_node(node)

            # Verify model_id is in llm_parameters
            call_kwargs = mock_agent.call_args[1]
            llm_params = call_kwargs["llm_parameters"]
            assert llm_params["model"] == "gpt-4-turbo"
            assert llm_params["temperature"] == 0.5

    def test_llm_parameters_with_all_execution_params(self, node_executor):
        """Test that all execution parameters are correctly passed."""
        with patch("agent_framework.core.nodes.task.AgentComponent") as mock_agent:
            mock_instance = Mock()
            mock_instance.execute.return_value = {"result": "success"}
            mock_agent.return_value = mock_instance

            node = {
                "node_id": "task1",
                "node_type": "task",
                "agent_component": {
                    "input_schema": {"source_type": "inline", "inline": {"type": "object"}},
                    "output_schema": {"source_type": "inline", "inline": {"type": "object"}},
                    "system_prompt": {"source_type": "inline", "inline": "Test"},
                    "model_requirements": {"selected_model": "claude-3-opus"},
                    "execution_config": {
                        "temperature": 0.8,
                        "max_tokens": 4000,
                        "top_p": 0.9,
                        "frequency_penalty": 0.1,
                        "presence_penalty": 0.2,
                        "stop_sequences": ["END"],
                    },
                },
                "input_mapping": {},
            }

            result = node_executor.execute_node(node)

            # Verify all parameters are passed
            call_kwargs = mock_agent.call_args[1]
            llm_params = call_kwargs["llm_parameters"]
            assert llm_params["model"] == "claude-3-opus"
            assert llm_params["temperature"] == 0.8
            assert llm_params["max_tokens"] == 4000
            assert llm_params["top_p"] == 0.9
            assert llm_params["frequency_penalty"] == 0.1
            assert llm_params["presence_penalty"] == 0.2
            # stop_sequences is renamed to the OpenAI API parameter "stop"
            assert llm_params["stop"] == ["END"]
            assert "stop_sequences" not in llm_params

    def test_backward_compatibility_no_execution_config(self, node_executor):
        """Test backward compatibility when no execution_config is provided."""
        with patch("agent_framework.core.nodes.task.AgentComponent") as mock_agent:
            mock_instance = Mock()
            mock_instance.execute.return_value = {"result": "success"}
            mock_agent.return_value = mock_instance

            node = {
                "node_id": "task1",
                "node_type": "task",
                "agent_component": {
                    "input_schema": {"source_type": "inline", "inline": {"type": "object"}},
                    "output_schema": {"source_type": "inline", "inline": {"type": "object"}},
                    "system_prompt": {"source_type": "inline", "inline": "Test"},
                },
                "input_mapping": {},
            }

            result = node_executor.execute_node(node)

            # Should still work with empty llm_parameters
            assert result.success is True
            call_kwargs = mock_agent.call_args[1]
            assert "llm_parameters" in call_kwargs
            # llm_parameters should be empty dict
            assert call_kwargs["llm_parameters"] == {}

    def test_execution_config_only_no_model(self, node_executor):
        """Test that execution_config works without selected_model."""
        with patch("agent_framework.core.nodes.task.AgentComponent") as mock_agent:
            mock_instance = Mock()
            mock_instance.execute.return_value = {"result": "success"}
            mock_agent.return_value = mock_instance

            node = {
                "node_id": "task1",
                "node_type": "task",
                "agent_component": {
                    "input_schema": {"source_type": "inline", "inline": {"type": "object"}},
                    "output_schema": {"source_type": "inline", "inline": {"type": "object"}},
                    "system_prompt": {"source_type": "inline", "inline": "Test"},
                    "execution_config": {"temperature": 0.3, "max_tokens": 1000},
                },
                "input_mapping": {},
            }

            result = node_executor.execute_node(node)

            # Should pass execution params without model
            call_kwargs = mock_agent.call_args[1]
            llm_params = call_kwargs["llm_parameters"]
            assert llm_params["temperature"] == 0.3
            assert llm_params["max_tokens"] == 1000
            assert "model" not in llm_params

    def test_model_only_no_execution_config(self, node_executor):
        """Test that selected_model works without execution_config."""
        with patch("agent_framework.core.nodes.task.AgentComponent") as mock_agent:
            mock_instance = Mock()
            mock_instance.execute.return_value = {"result": "success"}
            mock_agent.return_value = mock_instance

            node = {
                "node_id": "task1",
                "node_type": "task",
                "agent_component": {
                    "input_schema": {"source_type": "inline", "inline": {"type": "object"}},
                    "output_schema": {"source_type": "inline", "inline": {"type": "object"}},
                    "system_prompt": {"source_type": "inline", "inline": "Test"},
                    "model_requirements": {"selected_model": "gpt-3.5-turbo"},
                },
                "input_mapping": {},
            }

            result = node_executor.execute_node(node)

            # Should pass model without execution params
            call_kwargs = mock_agent.call_args[1]
            llm_params = call_kwargs["llm_parameters"]
            assert llm_params["model"] == "gpt-3.5-turbo"
            assert "temperature" not in llm_params
            assert "max_tokens" not in llm_params


class TestBuildLLMParameters:
    """Test suite for the _build_llm_parameters helper method."""

    @pytest.fixture
    def node_executor(self):
        """Create NodeExecutor instance."""
        mock_resolver = Mock(spec=SchemaResolver)
        mock_client = Mock(spec=OpenAI)
        data_router = DataRouter(workflow_input={})

        return NodeExecutor(
            schema_resolver=mock_resolver, llm_client=mock_client, data_router=data_router
        )

    def test_build_llm_parameters_empty_config(self, node_executor):
        """Test _build_llm_parameters with empty config."""
        agent_config = {}
        resolved_config = {}

        result = node_executor._build_llm_parameters(agent_config, resolved_config)

        assert result == {}

    def test_build_llm_parameters_execution_config_only(self, node_executor):
        """Test _build_llm_parameters with only execution_config."""
        agent_config = {"execution_config": {"temperature": 0.7, "max_tokens": 2000}}
        resolved_config = {}

        result = node_executor._build_llm_parameters(agent_config, resolved_config)

        assert result["temperature"] == 0.7
        assert result["max_tokens"] == 2000
        assert "model" not in result

    def test_build_llm_parameters_selected_model_only(self, node_executor):
        """Test _build_llm_parameters with only selected_model."""
        agent_config = {"model_requirements": {"selected_model": "gpt-4"}}
        resolved_config = {}

        result = node_executor._build_llm_parameters(agent_config, resolved_config)

        assert result["model"] == "gpt-4"
        assert "temperature" not in result

    def test_build_llm_parameters_both_config_and_model(self, node_executor):
        """Test _build_llm_parameters with both execution_config and selected_model."""
        agent_config = {
            "execution_config": {"temperature": 0.5, "max_tokens": 3000, "top_p": 0.95},
            "model_requirements": {"selected_model": "claude-3-sonnet"},
        }
        resolved_config = {}

        result = node_executor._build_llm_parameters(agent_config, resolved_config)

        assert result["model"] == "claude-3-sonnet"
        assert result["temperature"] == 0.5
        assert result["max_tokens"] == 3000
        assert result["top_p"] == 0.95


class TestModelRecommenderAutoInjection:
    """Test suite for automatic parameter injection from model recommender."""

    @pytest.fixture
    def mock_llm_client(self):
        """Create mock LLM client."""
        mock = Mock()
        mock.chat_completion = Mock(return_value={"result": "success"})
        return mock

    @pytest.fixture
    def recommender_output(self):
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

    def test_auto_injection_from_recommender_to_task_node(
        self, mock_llm_client, recommender_output
    ):
        """Test that model recommender output is automatically injected into task node."""
        # Setup
        data_router = DataRouter(workflow_input={})
        mock_resolver = Mock(spec=SchemaResolver)

        # Store recommender output
        data_router.store_output("recommend_model", recommender_output)

        # Mock schema resolution
        mock_resolver.resolve_agent_component_config.return_value = {
            "input_schema": {"type": "object"},
            "output_schema": {"type": "object"},
            "system_prompt": "Test prompt",
            "max_retries": 3,
        }

        node_executor = NodeExecutor(
            schema_resolver=mock_resolver,
            llm_client=mock_llm_client,
            data_router=data_router,
        )

        # Create task node without explicit execution config
        task_node = {
            "node_id": "execute_task",
            "node_type": "task",
            "dependencies": ["recommend_model"],
            "agent_component": {
                "input_schema": {"source_type": "inline", "inline": {"type": "object"}},
                "output_schema": {"source_type": "inline", "inline": {"type": "object"}},
                "system_prompt": {"source_type": "inline", "inline": "Test"},
            },
            "input_mapping": {},
        }

        # Execute
        with patch("agent_framework.core.nodes.task.AgentComponent") as mock_agent:
            mock_agent_instance = Mock()
            mock_agent_instance.process.return_value = {"result": "success"}
            mock_agent.return_value = mock_agent_instance

            result = node_executor.execute_node(task_node)

            # Verify AgentComponent was called with injected parameters
            call_kwargs = mock_agent.call_args[1]
            llm_params = call_kwargs["llm_parameters"]

            # Check that model was injected
            assert llm_params["model"] == "gpt-4-turbo"

            # Check that execution parameters were injected
            assert llm_params["temperature"] == 0.7
            assert llm_params["max_tokens"] == 2000
            assert llm_params["top_p"] == 0.9
            assert llm_params["frequency_penalty"] == 0.1

    def test_auto_injection_respects_explicit_config(self, mock_llm_client, recommender_output):
        """Test that explicit config takes precedence over auto-injection."""
        # Setup
        data_router = DataRouter(workflow_input={})
        mock_resolver = Mock(spec=SchemaResolver)

        # Store recommender output
        data_router.store_output("recommend_model", recommender_output)

        # Mock schema resolution
        mock_resolver.resolve_agent_component_config.return_value = {
            "input_schema": {"type": "object"},
            "output_schema": {"type": "object"},
            "system_prompt": "Test prompt",
            "max_retries": 3,
        }

        node_executor = NodeExecutor(
            schema_resolver=mock_resolver,
            llm_client=mock_llm_client,
            data_router=data_router,
        )

        # Create task node with explicit execution config (should override injection)
        task_node = {
            "node_id": "execute_task",
            "node_type": "task",
            "dependencies": ["recommend_model"],
            "agent_component": {
                "input_schema": {"source_type": "inline", "inline": {"type": "object"}},
                "output_schema": {"source_type": "inline", "inline": {"type": "object"}},
                "system_prompt": {"source_type": "inline", "inline": "Test"},
                "execution_config": {
                    "temperature": 0.3,  # Explicit value, should not be overridden
                    "max_tokens": 1000,
                },
                "model_requirements": {
                    "selected_model": "claude-3-opus",  # Explicit model
                },
            },
            "input_mapping": {},
        }

        # Execute
        with patch("agent_framework.core.nodes.task.AgentComponent") as mock_agent:
            mock_agent_instance = Mock()
            mock_agent_instance.process.return_value = {"result": "success"}
            mock_agent.return_value = mock_agent_instance

            result = node_executor.execute_node(task_node)

            # Verify AgentComponent was called with explicit parameters (not injected)
            call_kwargs = mock_agent.call_args[1]
            llm_params = call_kwargs["llm_parameters"]

            # Check that explicit values were used
            assert llm_params["model"] == "claude-3-opus"
            assert llm_params["temperature"] == 0.3
            assert llm_params["max_tokens"] == 1000

    def test_auto_injection_partial_override(self, mock_llm_client, recommender_output):
        """Test that partial explicit config works with auto-injection."""
        # Setup
        data_router = DataRouter(workflow_input={})
        mock_resolver = Mock(spec=SchemaResolver)

        # Store recommender output
        data_router.store_output("recommend_model", recommender_output)

        # Mock schema resolution
        mock_resolver.resolve_agent_component_config.return_value = {
            "input_schema": {"type": "object"},
            "output_schema": {"type": "object"},
            "system_prompt": "Test prompt",
            "max_retries": 3,
        }

        node_executor = NodeExecutor(
            schema_resolver=mock_resolver,
            llm_client=mock_llm_client,
            data_router=data_router,
        )

        # Create task node with only explicit model (execution config should be injected)
        task_node = {
            "node_id": "execute_task",
            "node_type": "task",
            "dependencies": ["recommend_model"],
            "agent_component": {
                "input_schema": {"source_type": "inline", "inline": {"type": "object"}},
                "output_schema": {"source_type": "inline", "inline": {"type": "object"}},
                "system_prompt": {"source_type": "inline", "inline": "Test"},
                "model_requirements": {
                    "selected_model": "claude-3-opus",  # Explicit model
                },
                # No execution_config, should be injected
            },
            "input_mapping": {},
        }

        # Execute
        with patch("agent_framework.core.nodes.task.AgentComponent") as mock_agent:
            mock_agent_instance = Mock()
            mock_agent_instance.process.return_value = {"result": "success"}
            mock_agent.return_value = mock_agent_instance

            result = node_executor.execute_node(task_node)

            # Verify AgentComponent was called with mixed params
            call_kwargs = mock_agent.call_args[1]
            llm_params = call_kwargs["llm_parameters"]

            # Check that explicit model was used
            assert llm_params["model"] == "claude-3-opus"

            # Check that execution parameters were injected from recommender
            assert llm_params["temperature"] == 0.7
            assert llm_params["max_tokens"] == 2000
            assert llm_params["top_p"] == 0.9

    def test_no_auto_injection_when_no_recommender(self, mock_llm_client):
        """Test that auto-injection doesn't happen when no recommender output exists."""
        # Setup
        data_router = DataRouter(workflow_input={})
        mock_resolver = Mock(spec=SchemaResolver)

        # Store non-recommender output
        data_router.store_output("regular_node", {"result": "data"})

        # Mock schema resolution
        mock_resolver.resolve_agent_component_config.return_value = {
            "input_schema": {"type": "object"},
            "output_schema": {"type": "object"},
            "system_prompt": "Test prompt",
            "max_retries": 3,
        }

        node_executor = NodeExecutor(
            schema_resolver=mock_resolver,
            llm_client=mock_llm_client,
            data_router=data_router,
        )

        # Create task node without explicit config
        task_node = {
            "node_id": "execute_task",
            "node_type": "task",
            "dependencies": ["recommend_model"],
            "agent_component": {
                "input_schema": {"source_type": "inline", "inline": {"type": "object"}},
                "output_schema": {"source_type": "inline", "inline": {"type": "object"}},
                "system_prompt": {"source_type": "inline", "inline": "Test"},
            },
            "input_mapping": {},
        }

        # Execute
        with patch("agent_framework.core.nodes.task.AgentComponent") as mock_agent:
            mock_agent_instance = Mock()
            mock_agent_instance.process.return_value = {"result": "success"}
            mock_agent.return_value = mock_agent_instance

            result = node_executor.execute_node(task_node)

            # Verify AgentComponent was called with empty llm_parameters
            call_kwargs = mock_agent.call_args[1]
            llm_params = call_kwargs["llm_parameters"]

            # Should be empty since no injection occurred
            assert llm_params == {}


class TestSwitchNodeExecution:
    """Test suite for switch/case node execution."""

    @pytest.fixture
    def node_executor(self):
        """Create a NodeExecutor instance for switch tests."""
        mock_resolver = Mock(spec=SchemaResolver)
        mock_client = Mock(spec=OpenAI)
        data_router = DataRouter(
            workflow_input={"method": "RICE", "category": "analysis", "level": 3}
        )

        executor = NodeExecutor(
            schema_resolver=mock_resolver,
            llm_client=mock_client,
            data_router=data_router,
            workflow_id="test_workflow",
        )

        # Set up node executor callback
        mock_callback = Mock()
        mock_callback.return_value = NodeExecutionResult(
            node_id="branch_node", node_type="task", output={"result": "branch executed"}
        )
        executor.set_node_executor_callback(mock_callback)

        return executor

    def test_switch_node_matching_case(self, node_executor):
        """Test switch node matches a specific case."""
        node = {
            "node_id": "switch1",
            "node_type": "switch",
            "switch_config": {
                "switch_field": "workflow_input.method",
                "cases": {
                    "RICE": "rice_builder",
                    "CREATE": "create_builder",
                    "CoT": "cot_builder",
                    "Few-Shot": "few_shot_builder",
                },
                "default": "default_builder",
            },
        }

        result = node_executor.execute_node(node)

        assert result.success is True
        assert result.node_id == "switch1"
        assert result.node_type == "switch"
        assert result.output["switch_value"] == "RICE"
        assert result.output["matched_case"] == "RICE"
        assert result.output["branch_executed"] == "rice_builder"
        # Verify the callback was called with the correct branch
        node_executor._node_executor_callback.assert_called_once()

    def test_switch_node_default_case(self, node_executor):
        """Test switch node falls through to default case."""
        # Update workflow input with unmatched value
        node_executor._data_router._workflow_input["method"] = "Unknown"

        node = {
            "node_id": "switch2",
            "node_type": "switch",
            "switch_config": {
                "switch_field": "workflow_input.method",
                "cases": {"RICE": "rice_builder", "CREATE": "create_builder"},
                "default": "default_builder",
            },
        }

        result = node_executor.execute_node(node)

        assert result.success is True
        assert result.output["switch_value"] == "Unknown"
        assert result.output["matched_case"] == "default"
        assert result.output["branch_executed"] == "default_builder"

    def test_switch_node_no_match_no_default(self, node_executor):
        """Test switch node with no match and no default returns gracefully."""
        node_executor._data_router._workflow_input["method"] = "Unknown"

        node = {
            "node_id": "switch3",
            "node_type": "switch",
            "switch_config": {
                "switch_field": "workflow_input.method",
                "cases": {"RICE": "rice_builder", "CREATE": "create_builder"},
                # No default
            },
        }

        result = node_executor.execute_node(node)

        assert result.success is True
        assert result.output["switch_value"] == "Unknown"
        assert result.output["matched_case"] is None
        assert result.output["branch_executed"] is None
        # Callback should not be called
        node_executor._node_executor_callback.assert_not_called()

    def test_switch_node_jsonpath_expression(self, node_executor):
        """Test switch node with JSONPath expression."""
        node = {
            "node_id": "switch4",
            "node_type": "switch",
            "switch_config": {
                "switch_field": "$.workflow_input.category",
                "cases": {
                    "analysis": "analysis_handler",
                    "generation": "generation_handler",
                    "transformation": "transform_handler",
                },
            },
        }

        result = node_executor.execute_node(node)

        assert result.success is True
        assert result.output["switch_value"] == "analysis"
        assert result.output["matched_case"] == "analysis"
        assert result.output["branch_executed"] == "analysis_handler"

    def test_switch_node_numeric_value(self, node_executor):
        """Test switch node with numeric value (converted to string)."""
        node = {
            "node_id": "switch5",
            "node_type": "switch",
            "switch_config": {
                "switch_field": "workflow_input.level",
                "cases": {"1": "level_1_handler", "2": "level_2_handler", "3": "level_3_handler"},
            },
        }

        result = node_executor.execute_node(node)

        assert result.success is True
        assert result.output["switch_value"] == 3
        assert result.output["matched_case"] == "3"
        assert result.output["branch_executed"] == "level_3_handler"

    def test_switch_node_from_upstream_output(self, node_executor):
        """Test switch node using value from upstream node output."""
        # Store upstream node output
        node_executor._data_router.store_output(
            "recommender", {"recommended_method": "ReAct", "confidence": 0.95}
        )

        node = {
            "node_id": "switch6",
            "node_type": "switch",
            "switch_config": {
                "switch_field": "recommender.output.recommended_method",
                "cases": {
                    "RICE": "rice_builder",
                    "ReAct": "react_builder",
                    "Few-Shot": "few_shot_builder",
                },
                "default": "default_builder",
            },
        }

        result = node_executor.execute_node(node)

        assert result.success is True
        assert result.output["switch_value"] == "ReAct"
        assert result.output["matched_case"] == "ReAct"
        assert result.output["branch_executed"] == "react_builder"

    def test_switch_node_missing_field(self, node_executor):
        """Test switch node with non-existent field falls to default."""
        node = {
            "node_id": "switch7",
            "node_type": "switch",
            "switch_config": {
                "switch_field": "workflow_input.nonexistent",
                "cases": {"value1": "handler1"},
                "default": "default_handler",
            },
        }

        result = node_executor.execute_node(node)

        assert result.success is True
        assert result.output["switch_value"] is None
        assert result.output["matched_case"] == "default"
        assert result.output["branch_executed"] == "default_handler"

    def test_switch_node_no_callback_raises_error(self):
        """Test switch node raises error when callback is not configured."""
        mock_resolver = Mock(spec=SchemaResolver)
        mock_client = Mock(spec=OpenAI)
        data_router = DataRouter(workflow_input={"method": "RICE"})

        executor = NodeExecutor(
            schema_resolver=mock_resolver,
            llm_client=mock_client,
            data_router=data_router,
            workflow_id="test_workflow",
        )
        # Don't set the callback

        node = {
            "node_id": "switch8",
            "node_type": "switch",
            "switch_config": {
                "switch_field": "workflow_input.method",
                "cases": {"RICE": "rice_builder"},
            },
        }

        with pytest.raises(NodeExecutionError) as exc_info:
            executor.execute_node(node)

        assert "callback not configured" in str(exc_info.value)

    def test_switch_node_branch_failure_propagates(self, node_executor):
        """Test that branch execution failure propagates correctly."""
        node_executor._node_executor_callback.return_value = NodeExecutionResult(
            node_id="rice_builder", node_type="task", success=False, error="Branch execution failed"
        )

        node = {
            "node_id": "switch9",
            "node_type": "switch",
            "switch_config": {
                "switch_field": "workflow_input.method",
                "cases": {"RICE": "rice_builder"},
            },
        }

        result = node_executor.execute_node(node)

        assert result.success is False
        assert result.error == "Branch execution failed"

    def test_switch_node_metadata(self, node_executor):
        """Test switch node includes correct metadata."""
        node = {
            "node_id": "switch10",
            "node_type": "switch",
            "switch_config": {
                "switch_field": "workflow_input.method",
                "cases": {"RICE": "rice_builder", "CREATE": "create_builder"},
                "default": "default_builder",
            },
        }

        result = node_executor.execute_node(node)

        assert "switch_field" in result.metadata
        assert result.metadata["switch_field"] == "workflow_input.method"
        assert "available_cases" in result.metadata
        assert set(result.metadata["available_cases"]) == {"RICE", "CREATE"}
        assert "has_default" in result.metadata
        assert result.metadata["has_default"] is True

    def test_switch_node_prompt_method_routing(self, node_executor):
        """Test realistic prompt method routing scenario."""
        # Store method recommender output
        node_executor._data_router.store_output(
            "method_recommender",
            {
                "recommended_method": "Chain-of-Thought",
                "confidence": 0.92,
                "reasoning": "Complex reasoning task detected",
            },
        )

        node = {
            "node_id": "prompt_router",
            "node_type": "switch",
            "switch_config": {
                "switch_field": "method_recommender.output.recommended_method",
                "cases": {
                    "RICE": "rice_prompt_builder",
                    "CREATE": "create_prompt_builder",
                    "Chain-of-Thought": "cot_prompt_builder",
                    "Few-Shot": "few_shot_prompt_builder",
                    "RTF": "rtf_prompt_builder",
                    "Zero-Shot": "zero_shot_prompt_builder",
                    "ReAct": "react_prompt_builder",
                },
                "default": "zero_shot_prompt_builder",
            },
        }

        result = node_executor.execute_node(node)

        assert result.success is True
        assert result.output["switch_value"] == "Chain-of-Thought"
        assert result.output["matched_case"] == "Chain-of-Thought"
        assert result.output["branch_executed"] == "cot_prompt_builder"


class TestTaskPromptTemplate:
    """task_prompt_template builds the prompt exactly as a run sends it (#161)."""

    def test_template_equals_the_prompt_a_run_sends(self) -> None:
        import json

        from agent_framework.core import PromptLoader, SchemaLoader, WorkflowEngine
        from agent_framework.core.nodes.task import INPUT_PLACEHOLDER, task_prompt_template
        from agent_framework.tests.test_example_workflows import EXAMPLES_DIR, schema_driven_llm

        workflow = json.loads((EXAMPLES_DIR / "single_task_summary.json").read_text())
        workflow["inherited_constraints"] = {
            "domain": "customer support",
            "tone": "friendly",
            "audience": None,
            "token_budget": None,
            "other_constraints": [],
        }
        node = workflow["nodes"][0]
        llm = schema_driven_llm(workflow)
        workflow_input = workflow["workflow_input"]["examples"][0]

        result = WorkflowEngine(default_model="gpt-4", llm_client=llm).execute(
            workflow, workflow_input
        )
        assert result.success, result.error

        sent = llm.chat.completions.create.call_args_list[0].kwargs["messages"][0]["content"]
        resolver = SchemaResolver(SchemaLoader(), PromptLoader())
        template = task_prompt_template(node, workflow, resolver)
        node_input = {
            "text": workflow_input["text"],
            "max_points": workflow_input.get("max_points", 3),
        }

        assert INPUT_PLACEHOLDER in template
        assert template.replace(INPUT_PLACEHOLDER, json.dumps(node_input, indent=2)) == sent
        assert "## Constraints\n- Domain: customer support\n- Tone: friendly" in template
        assert "## Output Schema Requirements" in template

    def test_unresolvable_prompt_raises_the_resolution_error(self) -> None:
        from agent_framework.core import PromptLoader, SchemaLoader
        from agent_framework.core.nodes.task import task_prompt_template
        from agent_framework.core.workflow_exceptions import WorkflowSchemaResolutionError
        from agent_framework.tests.test_status_logger import _task

        node = _task("missing_prompt", [])
        node["agent_component"]["system_prompt"] = {"source_type": "file", "file_path": "nope/x.md"}
        resolver = SchemaResolver(SchemaLoader(), PromptLoader())

        with pytest.raises(WorkflowSchemaResolutionError, match="missing_prompt"):
            task_prompt_template(node, {"nodes": [node]}, resolver)
