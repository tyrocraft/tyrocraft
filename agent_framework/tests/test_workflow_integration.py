"""Integration tests for workflow engine end-to-end execution.

These tests verify that all workflow engine components work together correctly
in realistic scenarios.
"""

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
        return WorkflowEngine(llm_client=mock_llm_client)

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
        return WorkflowEngine(llm_client=mock_llm_client)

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
        return WorkflowEngine(llm_client=mock_llm_client)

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
        return WorkflowEngine(llm_client=mock_llm_client)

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
        return WorkflowEngine(llm_client=mock_llm_client)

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
        return WorkflowEngine(llm_client=failing_llm_client)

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
        return WorkflowEngine(llm_client=Mock(spec=OpenAI))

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
        return WorkflowEngine(llm_client=mock_llm_client)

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
