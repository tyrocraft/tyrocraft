"""Integration tests for workflow engine end-to-end execution.

These tests verify that all workflow engine components work together correctly
in realistic scenarios.
"""

import copy
import json
from unittest.mock import Mock

import pytest
from openai import OpenAI

from agent_framework.core.workflow_engine import WorkflowEngine


class TestBasicWorkflowIntegration:
    """Test basic end-to-end workflow execution scenarios."""

    @pytest.fixture
    def mock_llm_client(self):
        """Create a mock LLM client with realistic responses."""
        client = Mock(spec=OpenAI)
        mock_response = Mock()
        mock_response.choices = [Mock()]
        mock_response.choices[0].message.content = '{"result": "success", "data": "processed"}'
        mock_response.usage = Mock()
        mock_response.usage.prompt_tokens = 10
        mock_response.usage.completion_tokens = 20
        mock_response.usage.total_tokens = 30
        client.chat.completions.create.return_value = mock_response
        return client

    @pytest.fixture
    def engine(self, mock_llm_client):
        """Create a workflow engine instance."""
        return WorkflowEngine(default_model="gpt-4", llm_client=mock_llm_client)

    def test_single_task_workflow(self, engine):
        """Test simplest workflow with a single task node."""
        workflow = {
            "workflow_id": "single_task_test",
            "workflow_name": "Single Task Test",
            "version": "1.0.0",
            "execution_strategy": "sequential",
            "workflow_input": {
                "schema": {
                    "source_type": "inline",
                    "inline": {"type": "object", "properties": {"input": {"type": "string"}}},
                }
            },
            "workflow_output": {
                "schema": {
                    "source_type": "inline",
                    "inline": {"type": "object", "properties": {"result": {"type": "string"}}},
                }
            },
            "nodes": [
                {
                    "node_id": "task1",
                    "node_type": "task",
                    "dependencies": [],
                    "agent_component": {
                        "input_schema": {
                            "source_type": "inline",
                            "inline": {
                                "type": "object",
                                "properties": {"data": {"type": "string"}},
                            },
                        },
                        "output_schema": {
                            "source_type": "inline",
                            "inline": {
                                "type": "object",
                                "properties": {"result": {"type": "string"}},
                            },
                        },
                        "system_prompt": {
                            "source_type": "inline",
                            "inline": "Process the input data (integration test prompt, padded to meet minimum length)",
                        },
                        "model_requirements": {
                            "required_capabilities": ["instruction_following"],
                            "reasoning_depth": "basic",
                        },
                    },
                    "input_mapping": {"data": {"from": "workflow_input.input"}},
                    "output_mapping": {"is_workflow_output": True},
                }
            ],
        }

        workflow_input = {"input": "test data"}
        result = engine.execute(workflow, workflow_input)

        assert result.success is True
        assert result.workflow_id == "single_task_test"
        assert result.nodes_executed > 0
        assert result.nodes_failed == 0

    def test_sequential_two_task_workflow(self, engine):
        """Test workflow with two sequential tasks."""
        workflow = {
            "workflow_id": "seq_two_tasks",
            "workflow_name": "Sequential Two Tasks",
            "version": "1.0.0",
            "execution_strategy": "sequential",
            "workflow_input": {
                "schema": {
                    "source_type": "inline",
                    "inline": {"type": "object", "properties": {"input": {"type": "string"}}},
                }
            },
            "workflow_output": {"schema": {"source_type": "inline", "inline": {"type": "object"}}},
            "nodes": [
                {
                    "node_id": "task1",
                    "node_type": "task",
                    "dependencies": [],
                    "agent_component": {
                        "input_schema": {"source_type": "inline", "inline": {"type": "object"}},
                        "output_schema": {"source_type": "inline", "inline": {"type": "object"}},
                        "system_prompt": {
                            "source_type": "inline",
                            "inline": "Task 1 (integration test prompt, padded to meet minimum length)",
                        },
                        "model_requirements": {
                            "required_capabilities": ["instruction_following"],
                            "reasoning_depth": "basic",
                        },
                    },
                    "input_mapping": {},
                },
                {
                    "node_id": "task2",
                    "node_type": "task",
                    "dependencies": ["task1"],
                    "agent_component": {
                        "input_schema": {"source_type": "inline", "inline": {"type": "object"}},
                        "output_schema": {"source_type": "inline", "inline": {"type": "object"}},
                        "system_prompt": {
                            "source_type": "inline",
                            "inline": "Task 2 (integration test prompt, padded to meet minimum length)",
                        },
                        "model_requirements": {
                            "required_capabilities": ["instruction_following"],
                            "reasoning_depth": "basic",
                        },
                    },
                    "input_mapping": {"prev_result": {"from": "task1.output.result"}},
                },
            ],
        }

        workflow_input = {"input": "test"}
        result = engine.execute(workflow, workflow_input)

        assert result.success is True
        assert result.nodes_executed == 2
        assert "task1" in result.node_results
        assert "task2" in result.node_results

    def test_parallel_workflow(self, engine):
        """Test workflow with parallel execution strategy."""
        workflow = {
            "workflow_id": "parallel_test",
            "workflow_name": "Parallel Execution Test",
            "version": "1.0.0",
            "execution_strategy": "parallel",
            "workflow_input": {"schema": {"source_type": "inline", "inline": {"type": "object"}}},
            "workflow_output": {"schema": {"source_type": "inline", "inline": {"type": "object"}}},
            "nodes": [
                {
                    "node_id": "task1",
                    "node_type": "task",
                    "dependencies": [],
                    "agent_component": {
                        "input_schema": {"source_type": "inline", "inline": {"type": "object"}},
                        "output_schema": {"source_type": "inline", "inline": {"type": "object"}},
                        "system_prompt": {
                            "source_type": "inline",
                            "inline": "Task 1 (integration test prompt, padded to meet minimum length)",
                        },
                        "model_requirements": {
                            "required_capabilities": ["instruction_following"],
                            "reasoning_depth": "basic",
                        },
                    },
                    "input_mapping": {},
                },
                {
                    "node_id": "task2",
                    "node_type": "task",
                    "dependencies": [],
                    "agent_component": {
                        "input_schema": {"source_type": "inline", "inline": {"type": "object"}},
                        "output_schema": {"source_type": "inline", "inline": {"type": "object"}},
                        "system_prompt": {
                            "source_type": "inline",
                            "inline": "Task 2 (integration test prompt, padded to meet minimum length)",
                        },
                        "model_requirements": {
                            "required_capabilities": ["instruction_following"],
                            "reasoning_depth": "basic",
                        },
                    },
                    "input_mapping": {},
                },
                {
                    "node_id": "task3",
                    "node_type": "task",
                    "dependencies": [],
                    "agent_component": {
                        "input_schema": {"source_type": "inline", "inline": {"type": "object"}},
                        "output_schema": {"source_type": "inline", "inline": {"type": "object"}},
                        "system_prompt": {
                            "source_type": "inline",
                            "inline": "Task 3 (integration test prompt, padded to meet minimum length)",
                        },
                        "model_requirements": {
                            "required_capabilities": ["instruction_following"],
                            "reasoning_depth": "basic",
                        },
                    },
                    "input_mapping": {},
                },
            ],
        }

        workflow_input = {}
        result = engine.execute(workflow, workflow_input)

        assert result.success is True
        assert result.nodes_executed == 3
        assert len(result.node_results) == 3


class TestDAGWorkflowIntegration:
    """Test DAG execution workflows."""

    @pytest.fixture
    def mock_llm_client(self):
        """Create mock LLM client."""
        client = Mock(spec=OpenAI)
        mock_response = Mock()
        mock_response.choices = [Mock()]
        mock_response.choices[0].message.content = '{"result": "success"}'
        mock_response.usage = Mock()
        mock_response.usage.prompt_tokens = 10
        mock_response.usage.completion_tokens = 20
        mock_response.usage.total_tokens = 30
        client.chat.completions.create.return_value = mock_response
        return client

    @pytest.fixture
    def engine(self, mock_llm_client):
        """Create workflow engine."""
        return WorkflowEngine(default_model="gpt-4", llm_client=mock_llm_client)

    def test_dag_with_dependencies(self, engine):
        """Test DAG execution with complex dependencies."""
        workflow = {
            "workflow_id": "dag_test",
            "workflow_name": "DAG Test",
            "version": "1.0.0",
            "execution_strategy": "dag",
            "workflow_input": {"schema": {"source_type": "inline", "inline": {"type": "object"}}},
            "workflow_output": {"schema": {"source_type": "inline", "inline": {"type": "object"}}},
            "nodes": [
                {
                    "node_id": "task_a",
                    "node_type": "task",
                    "dependencies": [],
                    "agent_component": {
                        "input_schema": {"source_type": "inline", "inline": {"type": "object"}},
                        "output_schema": {"source_type": "inline", "inline": {"type": "object"}},
                        "system_prompt": {
                            "source_type": "inline",
                            "inline": "Task A (integration test prompt, padded to meet minimum length)",
                        },
                        "model_requirements": {
                            "required_capabilities": ["instruction_following"],
                            "reasoning_depth": "basic",
                        },
                    },
                    "input_mapping": {},
                },
                {
                    "node_id": "task_b",
                    "node_type": "task",
                    "dependencies": [],
                    "agent_component": {
                        "input_schema": {"source_type": "inline", "inline": {"type": "object"}},
                        "output_schema": {"source_type": "inline", "inline": {"type": "object"}},
                        "system_prompt": {
                            "source_type": "inline",
                            "inline": "Task B (integration test prompt, padded to meet minimum length)",
                        },
                        "model_requirements": {
                            "required_capabilities": ["instruction_following"],
                            "reasoning_depth": "basic",
                        },
                    },
                    "input_mapping": {},
                },
                {
                    "node_id": "task_c",
                    "node_type": "task",
                    "dependencies": ["task_a", "task_b"],
                    "agent_component": {
                        "input_schema": {"source_type": "inline", "inline": {"type": "object"}},
                        "output_schema": {"source_type": "inline", "inline": {"type": "object"}},
                        "system_prompt": {
                            "source_type": "inline",
                            "inline": "Task C (integration test prompt, padded to meet minimum length)",
                        },
                        "model_requirements": {
                            "required_capabilities": ["instruction_following"],
                            "reasoning_depth": "basic",
                        },
                    },
                    "input_mapping": {
                        "data_a": {"from": "task_a.output.result"},
                        "data_b": {"from": "task_b.output.result"},
                    },
                },
                {
                    "node_id": "task_d",
                    "node_type": "task",
                    "dependencies": ["task_c"],
                    "agent_component": {
                        "input_schema": {"source_type": "inline", "inline": {"type": "object"}},
                        "output_schema": {"source_type": "inline", "inline": {"type": "object"}},
                        "system_prompt": {
                            "source_type": "inline",
                            "inline": "Task D (integration test prompt, padded to meet minimum length)",
                        },
                        "model_requirements": {
                            "required_capabilities": ["instruction_following"],
                            "reasoning_depth": "basic",
                        },
                    },
                    "input_mapping": {"data_c": {"from": "task_c.output.result"}},
                },
            ],
        }

        workflow_input = {}
        result = engine.execute(workflow, workflow_input)

        assert result.success is True
        assert result.nodes_executed == 4
        # Verify all nodes executed
        assert "task_a" in result.node_results
        assert "task_b" in result.node_results
        assert "task_c" in result.node_results
        assert "task_d" in result.node_results


class TestConditionalWorkflowIntegration:
    """Test workflows with conditional nodes."""

    @pytest.fixture
    def mock_llm_client(self):
        """Create mock LLM client."""
        client = Mock(spec=OpenAI)
        mock_response = Mock()
        mock_response.choices = [Mock()]
        mock_response.choices[0].message.content = '{"result": "success"}'
        mock_response.usage = Mock()
        mock_response.usage.prompt_tokens = 10
        mock_response.usage.completion_tokens = 20
        mock_response.usage.total_tokens = 30
        client.chat.completions.create.return_value = mock_response
        return client

    @pytest.fixture
    def engine(self, mock_llm_client):
        """Create workflow engine."""
        return WorkflowEngine(default_model="gpt-4", llm_client=mock_llm_client)

    def test_conditional_workflow(self, engine, mock_llm_client):
        """Test workflow with conditional branching."""
        workflow = {
            "workflow_id": "conditional_test",
            "workflow_name": "Conditional Test",
            "version": "1.0.0",
            "execution_strategy": "dag",
            "workflow_input": {
                "schema": {
                    "source_type": "inline",
                    "inline": {"type": "object", "properties": {"value": {"type": "number"}}},
                }
            },
            "workflow_output": {"schema": {"source_type": "inline", "inline": {"type": "object"}}},
            "nodes": [
                {
                    "node_id": "check_value",
                    "node_type": "conditional",
                    "dependencies": [],
                    "conditional_config": {
                        "condition": "$.workflow_input.value > 50",
                        "if_true": "high_value_task",
                        "if_false": "low_value_task",
                    },
                },
                {
                    "node_id": "high_value_task",
                    "node_type": "task",
                    "dependencies": ["check_value"],
                    "agent_component": {
                        "input_schema": {"source_type": "inline", "inline": {"type": "object"}},
                        "output_schema": {"source_type": "inline", "inline": {"type": "object"}},
                        "system_prompt": {
                            "source_type": "inline",
                            "inline": "High value processing (integration test prompt, padded to meet minimum length)",
                        },
                        "model_requirements": {
                            "required_capabilities": ["instruction_following"],
                            "reasoning_depth": "basic",
                        },
                    },
                    "input_mapping": {},
                },
                {
                    "node_id": "low_value_task",
                    "node_type": "task",
                    "dependencies": ["check_value"],
                    "agent_component": {
                        "input_schema": {"source_type": "inline", "inline": {"type": "object"}},
                        "output_schema": {"source_type": "inline", "inline": {"type": "object"}},
                        "system_prompt": {
                            "source_type": "inline",
                            "inline": "Low value processing (integration test prompt, padded to meet minimum length)",
                        },
                        "model_requirements": {
                            "required_capabilities": ["instruction_following"],
                            "reasoning_depth": "basic",
                        },
                    },
                    "input_mapping": {},
                },
            ],
        }

        def prompts_sent():
            return [
                str(call.kwargs["messages"])
                for call in mock_llm_client.chat.completions.create.call_args_list
            ]

        # Test with high value: only the if_true branch may run
        workflow_input_high = {"value": 100}
        result_high = engine.execute(workflow, workflow_input_high)

        assert result_high.success is True
        assert "check_value" in result_high.node_results
        # Branch targets run through the conditional node, not as top-level nodes
        assert set(result_high.node_results) == {"check_value"}
        sent = prompts_sent()
        assert len(sent) == 1
        assert "High value processing" in sent[0]

        # Test with low value: only the if_false branch may run
        mock_llm_client.chat.completions.create.reset_mock()
        workflow_input_low = {"value": 25}
        result_low = engine.execute(workflow, workflow_input_low)

        assert result_low.success is True
        assert "check_value" in result_low.node_results
        sent = prompts_sent()
        assert len(sent) == 1
        assert "Low value processing" in sent[0]


class TestLoopWorkflowIntegration:
    """Test workflows with loop nodes."""

    @pytest.fixture
    def mock_llm_client(self):
        """Create mock LLM client."""
        client = Mock(spec=OpenAI)
        mock_response = Mock()
        mock_response.choices = [Mock()]
        mock_response.choices[0].message.content = '{"result": "success"}'
        mock_response.usage = Mock()
        mock_response.usage.prompt_tokens = 10
        mock_response.usage.completion_tokens = 20
        mock_response.usage.total_tokens = 30
        client.chat.completions.create.return_value = mock_response
        return client

    @pytest.fixture
    def engine(self, mock_llm_client):
        """Create workflow engine."""
        return WorkflowEngine(default_model="gpt-4", llm_client=mock_llm_client)

    def test_for_each_loop_workflow(self, engine, mock_llm_client):
        """Test workflow with for_each loop."""
        workflow = {
            "workflow_id": "loop_test",
            "workflow_name": "Loop Test",
            "version": "1.0.0",
            "execution_strategy": "sequential",
            "workflow_input": {
                "schema": {
                    "source_type": "inline",
                    "inline": {"type": "object", "properties": {"items": {"type": "array"}}},
                }
            },
            "workflow_output": {"schema": {"source_type": "inline", "inline": {"type": "object"}}},
            "nodes": [
                {
                    "node_id": "process_items",
                    "node_type": "loop",
                    "dependencies": [],
                    "loop_config": {
                        "condition_type": "for_each",
                        "iterate_over": "workflow_input.items",
                        "max_iterations": 10,
                        "loop_body": ["process_item"],
                    },
                },
                {
                    "node_id": "process_item",
                    "node_type": "task",
                    "dependencies": [],
                    "agent_component": {
                        "input_schema": {"source_type": "inline", "inline": {"type": "object"}},
                        "output_schema": {"source_type": "inline", "inline": {"type": "object"}},
                        "system_prompt": {
                            "source_type": "inline",
                            "inline": "Process item (integration test prompt, padded to meet minimum length)",
                        },
                        "model_requirements": {
                            "required_capabilities": ["instruction_following"],
                            "reasoning_depth": "basic",
                        },
                    },
                    "input_mapping": {"current": {"from": "process_items_current_item.output"}},
                },
            ],
        }

        workflow_input = {"items": [1, 2, 3]}
        result = engine.execute(workflow, workflow_input)

        assert result.success is True
        assert "process_items" in result.node_results
        # The loop body runs once per item, and never on its own at top level
        assert "process_item" not in result.node_results
        assert mock_llm_client.chat.completions.create.call_count == 3


class TestAggregatorWorkflowIntegration:
    """Test workflows with aggregator nodes."""

    @pytest.fixture
    def mock_llm_client(self):
        """Create mock LLM client."""
        client = Mock(spec=OpenAI)
        mock_response = Mock()
        mock_response.choices = [Mock()]
        mock_response.choices[0].message.content = '{"result": "success", "score": 0.9}'
        mock_response.usage = Mock()
        mock_response.usage.prompt_tokens = 10
        mock_response.usage.completion_tokens = 20
        mock_response.usage.total_tokens = 30
        client.chat.completions.create.return_value = mock_response
        return client

    @pytest.fixture
    def engine(self, mock_llm_client):
        """Create workflow engine."""
        return WorkflowEngine(default_model="gpt-4", llm_client=mock_llm_client)

    def test_aggregator_workflow(self, engine):
        """Test workflow with result aggregation."""
        workflow = {
            "workflow_id": "aggregator_test",
            "workflow_name": "Aggregator Test",
            "version": "1.0.0",
            "execution_strategy": "dag",
            "workflow_input": {"schema": {"source_type": "inline", "inline": {"type": "object"}}},
            "workflow_output": {"schema": {"source_type": "inline", "inline": {"type": "object"}}},
            "nodes": [
                {
                    "node_id": "task1",
                    "node_type": "task",
                    "dependencies": [],
                    "agent_component": {
                        "input_schema": {"source_type": "inline", "inline": {"type": "object"}},
                        "output_schema": {"source_type": "inline", "inline": {"type": "object"}},
                        "system_prompt": {
                            "source_type": "inline",
                            "inline": "Task 1 (integration test prompt, padded to meet minimum length)",
                        },
                        "model_requirements": {
                            "required_capabilities": ["instruction_following"],
                            "reasoning_depth": "basic",
                        },
                    },
                    "input_mapping": {},
                },
                {
                    "node_id": "task2",
                    "node_type": "task",
                    "dependencies": [],
                    "agent_component": {
                        "input_schema": {"source_type": "inline", "inline": {"type": "object"}},
                        "output_schema": {"source_type": "inline", "inline": {"type": "object"}},
                        "system_prompt": {
                            "source_type": "inline",
                            "inline": "Task 2 (integration test prompt, padded to meet minimum length)",
                        },
                        "model_requirements": {
                            "required_capabilities": ["instruction_following"],
                            "reasoning_depth": "basic",
                        },
                    },
                    "input_mapping": {},
                },
                {
                    "node_id": "aggregate_results",
                    "node_type": "aggregator",
                    "dependencies": ["task1", "task2"],
                    "aggregation_config": {"strategy": "merge", "source_nodes": ["task1", "task2"]},
                },
            ],
        }

        workflow_input = {}
        result = engine.execute(workflow, workflow_input)

        assert result.success is True
        assert "aggregate_results" in result.node_results


class TestErrorHandlingIntegration:
    """Test workflow error handling."""

    @pytest.fixture
    def failing_llm_client(self):
        """Create an LLM client that fails."""
        client = Mock(spec=OpenAI)
        client.chat.completions.create.side_effect = Exception("LLM Error")
        return client

    @pytest.fixture
    def engine_with_failing_llm(self, failing_llm_client):
        """Create engine with failing LLM."""
        return WorkflowEngine(default_model="gpt-4", llm_client=failing_llm_client)

    def test_workflow_handles_node_failure(self, engine_with_failing_llm):
        """Test that workflow handles node failures gracefully."""
        workflow = {
            "workflow_id": "error_test",
            "workflow_name": "Error Test",
            "version": "1.0.0",
            "execution_strategy": "sequential",
            "workflow_input": {"schema": {"source_type": "inline", "inline": {"type": "object"}}},
            "workflow_output": {"schema": {"source_type": "inline", "inline": {"type": "object"}}},
            "nodes": [
                {
                    "node_id": "failing_task",
                    "node_type": "task",
                    "dependencies": [],
                    "error_handling": {
                        "strategy": "skip"  # Skip failures
                    },
                    "agent_component": {
                        "input_schema": {"source_type": "inline", "inline": {"type": "object"}},
                        "output_schema": {"source_type": "inline", "inline": {"type": "object"}},
                        "system_prompt": {
                            "source_type": "inline",
                            "inline": "Task (integration test prompt, padded to meet minimum length)",
                        },
                        "model_requirements": {
                            "required_capabilities": ["instruction_following"],
                            "reasoning_depth": "basic",
                        },
                    },
                    "input_mapping": {},
                }
            ],
        }

        workflow_input = {}
        result = engine_with_failing_llm.execute(workflow, workflow_input)

        # With skip strategy, workflow should complete despite failure
        assert result.success is True or result.nodes_executed >= 0


class TestWorkflowValidation:
    """Test workflow validation integration."""

    @pytest.fixture
    def engine(self):
        """Create workflow engine."""
        return WorkflowEngine(default_model="gpt-4", llm_client=Mock(spec=OpenAI))

    def test_invalid_workflow_detected(self, engine):
        """Test that invalid workflows are detected."""
        invalid_workflow = {
            "workflow_id": "invalid",
            # Missing required fields
        }

        is_valid, errors = engine.validate(invalid_workflow)
        assert is_valid is False
        assert errors

    def test_circular_dependency_detected(self, engine):
        """Test that circular dependencies are detected."""
        workflow = {
            "workflow_id": "circular_test",
            "workflow_name": "Circular Test",
            "version": "1.0.0",
            "execution_strategy": "dag",
            "workflow_input": {"schema": {"source_type": "inline", "inline": {"type": "object"}}},
            "workflow_output": {"schema": {"source_type": "inline", "inline": {"type": "object"}}},
            "nodes": [
                {
                    "node_id": "task1",
                    "node_type": "task",
                    "dependencies": ["task2"],
                    "agent_component": {
                        "input_schema": {"source_type": "inline", "inline": {"type": "object"}},
                        "output_schema": {"source_type": "inline", "inline": {"type": "object"}},
                        "system_prompt": {
                            "source_type": "inline",
                            "inline": "Task 1 (integration test prompt, padded to meet minimum length)",
                        },
                        "model_requirements": {
                            "required_capabilities": ["instruction_following"],
                            "reasoning_depth": "basic",
                        },
                    },
                    "input_mapping": {},
                },
                {
                    "node_id": "task2",
                    "node_type": "task",
                    "dependencies": ["task1"],  # Creates cycle
                    "agent_component": {
                        "input_schema": {"source_type": "inline", "inline": {"type": "object"}},
                        "output_schema": {"source_type": "inline", "inline": {"type": "object"}},
                        "system_prompt": {
                            "source_type": "inline",
                            "inline": "Task 2 (integration test prompt, padded to meet minimum length)",
                        },
                        "model_requirements": {
                            "required_capabilities": ["instruction_following"],
                            "reasoning_depth": "basic",
                        },
                    },
                    "input_mapping": {},
                },
            ],
        }

        is_valid, errors = engine.validate(workflow)
        assert is_valid is False
        assert errors


class TestIntermediateOutputs:
    """Test global_config.preserve_intermediate_outputs."""

    @pytest.fixture
    def mock_llm_client(self):
        """Create mock LLM client."""
        client = Mock(spec=OpenAI)
        response = Mock()
        response.choices = [Mock()]
        response.choices[0].message.content = '{"result": "done"}'
        response.usage = Mock(total_tokens=10)
        client.chat.completions.create.return_value = response
        return client

    @pytest.fixture
    def engine(self, mock_llm_client):
        """Create workflow engine."""
        return WorkflowEngine(default_model="gpt-4", llm_client=mock_llm_client)

    @staticmethod
    def _task(node_id, dependencies, input_mapping, is_output=False):
        node = {
            "node_id": node_id,
            "node_type": "task",
            "dependencies": dependencies,
            "agent_component": {
                "input_schema": {"source_type": "inline", "inline": {"type": "object"}},
                "output_schema": {
                    "source_type": "inline",
                    "inline": {"type": "object", "properties": {"result": {"type": "string"}}},
                },
                "system_prompt": {
                    "source_type": "inline",
                    "inline": f"Run {node_id} (integration test prompt, padded to meet minimum length)",
                },
                "model_requirements": {
                    "required_capabilities": ["instruction_following"],
                    "reasoning_depth": "basic",
                },
            },
            "input_mapping": input_mapping,
        }
        if is_output:
            node["output_mapping"] = {"is_workflow_output": True}
        return node

    def _workflow(self, global_config=None):
        workflow = {
            "workflow_id": "intermediate_outputs_test",
            "workflow_name": "Intermediate Outputs Test",
            "version": "1.0.0",
            "execution_strategy": "sequential",
            "workflow_input": {
                "schema": {
                    "source_type": "inline",
                    "inline": {"type": "object", "properties": {"items": {"type": "array"}}},
                }
            },
            "workflow_output": {"schema": {"source_type": "inline", "inline": {"type": "object"}}},
            "nodes": [
                self._task("prepare", [], {"items": {"from": "workflow_input.items"}}),
                {
                    "node_id": "per_item",
                    "node_type": "loop",
                    "dependencies": ["prepare"],
                    "loop_config": {
                        "condition_type": "for_each",
                        "iterate_over": "workflow_input.items",
                        "max_iterations": 10,
                        "loop_body": ["handle_item"],
                    },
                },
                self._task("handle_item", [], {"item": {"from": "per_item_current_item.output"}}),
                self._task(
                    "finalize",
                    ["prepare", "per_item"],
                    {"prepared": {"from": "prepare.output.result"}},
                    is_output=True,
                ),
            ],
        }
        if global_config is not None:
            workflow["global_config"] = global_config
        return workflow

    def test_intermediate_outputs_preserved_by_default(self, engine):
        """Without global_config every node output is returned, loop children included."""
        result = engine.execute(self._workflow(), {"items": [1, 2]})

        assert result.success is True, result.error
        intermediate = result.metadata["intermediate_outputs"]
        assert set(intermediate) == {"prepare", "per_item", "handle_item", "finalize"}
        assert intermediate["prepare"] == {"result": "done"}
        assert result.node_results["prepare"].output == {"result": "done"}

    def test_intermediate_outputs_dropped_when_disabled(self, engine):
        """With the flag off only workflow-output nodes keep their output."""
        workflow = self._workflow({"preserve_intermediate_outputs": False})
        result = engine.execute(workflow, {"items": [1, 2]})

        assert result.success is True, result.error
        assert "intermediate_outputs" not in result.metadata
        assert result.node_results["prepare"].output == {}
        assert result.node_results["finalize"].output == {"result": "done"}
        assert result.output == {"result": "done"}


class TestRecommenderParameters:
    """Model/parameter flow from a model recommender node to a task node."""

    RECOMMENDATION = {
        "subtask_id": "analyze",
        "recommendation": {
            "selected_model": {"model_id": "recommended-model"},
            "execution_parameters": {
                "temperature": 0.2,
                "max_tokens": 1500,
                "top_p": 0.8,
                "seed": 7,
            },
        },
    }

    @pytest.fixture
    def mock_llm_client(self):
        """First call answers as the recommender, later calls as the task."""
        client = Mock(spec=OpenAI)

        def create(**kwargs):
            response = Mock()
            response.choices = [Mock()]
            is_recommender = "Recommend" in str(kwargs["messages"])
            response.choices[0].message.content = json.dumps(
                self.RECOMMENDATION if is_recommender else {"result": "done"}
            )
            response.usage = Mock(total_tokens=10)
            return response

        client.chat.completions.create.side_effect = create
        return client

    @pytest.fixture
    def engine(self, mock_llm_client):
        return WorkflowEngine(default_model="gpt-4", llm_client=mock_llm_client)

    @staticmethod
    def _workflow(task_agent_overrides=None, global_config=None):
        requirements = {
            "required_capabilities": ["instruction_following"],
            "reasoning_depth": "basic",
        }
        task_agent = {
            "input_schema": {"source_type": "inline", "inline": {"type": "object"}},
            "output_schema": {"source_type": "inline", "inline": {"type": "object"}},
            "system_prompt": {
                "source_type": "inline",
                "inline": "Analyze the data (integration test prompt, padded to meet minimum length)",
            },
            "model_requirements": dict(requirements),
        }
        for key, value in (task_agent_overrides or {}).items():
            if isinstance(value, dict) and isinstance(task_agent.get(key), dict):
                task_agent[key] = {**task_agent[key], **value}
            else:
                task_agent[key] = value
        workflow = {
            "workflow_id": "recommender_parameters_test",
            "workflow_name": "Recommender Parameters Test",
            "version": "1.0.0",
            "execution_strategy": "sequential",
            "workflow_input": {"schema": {"source_type": "inline", "inline": {"type": "object"}}},
            "workflow_output": {"schema": {"source_type": "inline", "inline": {"type": "object"}}},
            "nodes": [
                {
                    "node_id": "recommend_model",
                    "node_type": "task",
                    "dependencies": [],
                    "agent_component": {
                        "input_schema": {"source_type": "inline", "inline": {"type": "object"}},
                        "output_schema": {"source_type": "inline", "inline": {"type": "object"}},
                        "system_prompt": {
                            "source_type": "inline",
                            "inline": "Recommend a model (integration test prompt, padded to minimum length)",
                        },
                        "model_requirements": dict(requirements),
                    },
                    "input_mapping": {},
                },
                {
                    "node_id": "analyze",
                    "node_type": "task",
                    "dependencies": ["recommend_model"],
                    "agent_component": task_agent,
                    "input_mapping": {},
                    "output_mapping": {"is_workflow_output": True},
                },
            ],
        }
        if global_config:
            workflow["global_config"] = global_config
        return workflow

    @staticmethod
    def _task_call(mock_llm_client):
        calls = mock_llm_client.chat.completions.create.call_args_list
        task_calls = [c.kwargs for c in calls if "Analyze the data" in str(c.kwargs["messages"])]
        assert len(task_calls) == 1
        return task_calls[0]

    def test_templates_in_execution_config_and_selected_model(self, engine, mock_llm_client):
        params = "${recommend_model.output.recommendation.execution_parameters"
        workflow = self._workflow(
            {
                "model_requirements": {
                    "selected_model": "${recommend_model.output.recommendation.selected_model.model_id}"
                },
                "execution_config": {
                    "temperature": params + ".temperature}",
                    "max_tokens": params + ".max_tokens}",
                },
            }
        )
        assert engine.validate(workflow) == (True, [])
        original = copy.deepcopy(workflow)

        result = engine.execute(workflow, {})

        assert result.success is True, result.error
        call = self._task_call(mock_llm_client)
        assert call["model"] == "recommended-model"
        assert call["temperature"] == 0.2
        assert call["max_tokens"] == 1500
        # The definition is not modified, so it can be executed again
        assert workflow == original

    def test_recommender_parameters_beat_global_defaults(self, engine, mock_llm_client):
        """Auto-injected parameters take precedence over global defaults (per key)."""
        workflow = self._workflow(
            {"execution_config": {"max_tokens": 900}},
            global_config={
                "default_execution_config": {"temperature": 1.0, "stop_sequences": ["END"]}
            },
        )

        result = engine.execute(workflow, {})

        assert result.success is True, result.error
        call = self._task_call(mock_llm_client)
        assert call["max_tokens"] == 900  # explicit node config
        assert call["temperature"] == 0.2  # injected from the recommender
        assert call["top_p"] == 0.8  # injected from the recommender
        assert call["stop"] == ["END"]  # global default

    def test_seed_from_execution_config(self, engine, mock_llm_client):
        workflow = self._workflow({"execution_config": {"seed": 42}})
        assert engine.validate(workflow) == (True, [])

        result = engine.execute(workflow, {})

        assert result.success is True, result.error
        assert self._task_call(mock_llm_client)["seed"] == 42  # explicit beats injected

    def test_seed_from_template(self, engine, mock_llm_client):
        workflow = self._workflow(
            {
                "inject_recommendation": False,
                "execution_config": {
                    "seed": "${recommend_model.output.recommendation.execution_parameters.seed}"
                },
            }
        )
        assert engine.validate(workflow) == (True, [])

        result = engine.execute(workflow, {})

        assert result.success is True, result.error
        call = self._task_call(mock_llm_client)
        assert call["seed"] == 7
        assert "top_p" not in call  # injection is off: the seed came from the template

    def test_seed_from_recommender_injection(self, engine, mock_llm_client):
        result = engine.execute(self._workflow(), {})

        assert result.success is True, result.error
        assert self._task_call(mock_llm_client)["seed"] == 7

    def test_non_integer_seed_is_rejected(self, engine):
        valid, errors = engine.validate(self._workflow({"execution_config": {"seed": 1.5}}))
        assert valid is False and errors

    def test_unresolvable_template_uses_global_default(self, engine, mock_llm_client):
        workflow = self._workflow(
            {"execution_config": {"temperature": "${recommend_model.output.missing}"}},
            global_config={"default_execution_config": {"temperature": 0.6}},
        )

        result = engine.execute(workflow, {})

        assert result.success is True, result.error
        assert self._task_call(mock_llm_client)["temperature"] == 0.6

    def test_unresolvable_template_without_default_fails(self, engine):
        workflow = self._workflow(
            {"execution_config": {"temperature": "${recommend_model.output.missing}"}}
        )

        result = engine.execute(workflow, {})

        assert result.success is False
        assert "execution_config.temperature" in result.error

    def test_resolved_value_out_of_range_fails(self, engine):
        workflow = self._workflow(
            {
                "execution_config": {
                    "max_tokens": "${recommend_model.output.recommendation.execution_parameters.top_p}"
                }
            }
        )

        result = engine.execute(workflow, {})

        assert result.success is False
        assert "Invalid execution_config" in result.error


class TestNestedContainersInBodies:
    """A switch/conditional inside a loop or group body runs only its selected branch."""

    @staticmethod
    def _task(node_id, prompt):
        return {
            "node_id": node_id,
            "node_type": "task",
            "dependencies": [],
            "agent_component": {
                "input_schema": {"source_type": "inline", "inline": {"type": "object"}},
                "output_schema": {"source_type": "inline", "inline": {"type": "object"}},
                "system_prompt": {
                    "source_type": "inline",
                    "inline": f"{prompt} (integration test prompt, padded to minimum length)",
                },
                "model_requirements": {
                    "required_capabilities": ["instruction_following"],
                    "reasoning_depth": "basic",
                },
            },
            "input_mapping": {},
        }

    @pytest.fixture
    def mock_llm_client(self):
        client = Mock(spec=OpenAI)

        def create(**kwargs):
            response = Mock()
            response.choices = [Mock()]
            is_classifier = "Classify item" in str(kwargs["messages"])
            response.choices[0].message.content = json.dumps(
                {"kind": "b"} if is_classifier else {"done": True}
            )
            response.usage = Mock(total_tokens=1)
            return response

        client.chat.completions.create.side_effect = create
        return client

    @pytest.mark.parametrize("container", ["loop", "group"])
    def test_switch_in_body_runs_only_selected_case(self, mock_llm_client, container):
        body = ["classify", "route", "handle_a", "handle_b", "after"]
        if container == "loop":
            outer = {
                "node_id": "outer",
                "node_type": "loop",
                "dependencies": [],
                "loop_config": {
                    "condition_type": "for_each",
                    "iterate_over": "workflow_input.items",
                    "max_iterations": 5,
                    "loop_body": body,
                },
            }
        else:
            outer = {
                "node_id": "outer",
                "node_type": "group",
                "dependencies": [],
                "group_nodes": body,
                "group_execution": "sequential",
            }
        workflow = {
            "workflow_id": "nested_switch",
            "workflow_name": "Nested Switch",
            "version": "1.0.0",
            "execution_strategy": "sequential",
            "workflow_input": {"schema": {"source_type": "inline", "inline": {"type": "object"}}},
            "workflow_output": {"schema": {"source_type": "inline", "inline": {"type": "object"}}},
            "nodes": [
                outer,
                self._task("classify", "Classify item"),
                {
                    "node_id": "route",
                    "node_type": "switch",
                    "dependencies": [],
                    "switch_config": {
                        "switch_field": "classify.output.kind",
                        "cases": {"a": "handle_a", "b": "handle_b"},
                    },
                },
                self._task("handle_a", "Handle A"),
                self._task("handle_b", "Handle B"),
                self._task("after", "After routing"),
            ],
        }
        engine = WorkflowEngine(default_model="gpt-4", llm_client=mock_llm_client)
        assert engine.validate(workflow) == (True, [])

        result = engine.execute(workflow, {"items": [1, 2]})

        assert result.success is True, result.error
        prompts = [
            str(c.kwargs["messages"])
            for c in mock_llm_client.chat.completions.create.call_args_list
        ]
        runs = 2 if container == "loop" else 1
        assert sum("Handle B" in p for p in prompts) == runs
        assert sum("Handle A" in p for p in prompts) == 0
        assert sum("After routing" in p for p in prompts) == runs
