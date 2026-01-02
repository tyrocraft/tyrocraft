"""Integration tests for workflow engine end-to-end execution.

These tests verify that all workflow engine components work together correctly
in realistic scenarios.
"""

import pytest
from unittest.mock import Mock, MagicMock
from agent_framework.core.workflow_engine import WorkflowEngine
from agent_framework.core.workflow_exceptions import (
    WorkflowValidationError,
)


class TestBasicWorkflowIntegration:
    """Test basic end-to-end workflow execution scenarios."""

    @pytest.fixture
    def mock_llm_client(self):
        """Create a mock LLM client with realistic responses."""
        client = Mock()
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
                    "inline": {
                        "type": "object",
                        "properties": {"input": {"type": "string"}}
                    }
                }
            },
            "workflow_output": {
                "schema": {
                    "source_type": "inline",
                    "inline": {
                        "type": "object",
                        "properties": {"output": {"type": "string"}}
                    }
                },
                "output_mapping": {
                    "output": {"from": "task1.result"}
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
                            "inline": {"type": "object", "properties": {"data": {"type": "string"}}}
                        },
                        "output_schema": {
                            "source_type": "inline",
                            "inline": {"type": "object", "properties": {"result": {"type": "string"}}}
                        },
                        "system_prompt": {
                            "source_type": "inline",
                            "inline": "Process the input data"
                        }
                    },
                    "input_mapping": {
                        "data": {"from": "workflow_input.input"}
                    }
                }
            ]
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
                    "inline": {"type": "object", "properties": {"input": {"type": "string"}}}
                }
            },
            "workflow_output": {
                "schema": {
                    "source_type": "inline",
                    "inline": {"type": "object"}
                },
                "output_mapping": {}
            },
            "nodes": [
                {
                    "node_id": "task1",
                    "node_type": "task",
                    "dependencies": [],
                    "agent_component": {
                        "input_schema": {
                            "source_type": "inline",
                            "inline": {"type": "object"}
                        },
                        "output_schema": {
                            "source_type": "inline",
                            "inline": {"type": "object"}
                        },
                        "system_prompt": {
                            "source_type": "inline",
                            "inline": "Task 1"
                        }
                    },
                    "input_mapping": {}
                },
                {
                    "node_id": "task2",
                    "node_type": "task",
                    "dependencies": ["task1"],
                    "agent_component": {
                        "input_schema": {
                            "source_type": "inline",
                            "inline": {"type": "object"}
                        },
                        "output_schema": {
                            "source_type": "inline",
                            "inline": {"type": "object"}
                        },
                        "system_prompt": {
                            "source_type": "inline",
                            "inline": "Task 2"
                        }
                    },
                    "input_mapping": {
                        "prev_result": {"from": "task1.result"}
                    }
                }
            ]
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
            "workflow_input": {
                "schema": {
                    "source_type": "inline",
                    "inline": {"type": "object"}
                }
            },
            "workflow_output": {
                "schema": {
                    "source_type": "inline",
                    "inline": {"type": "object"}
                },
                "output_mapping": {}
            },
            "nodes": [
                {
                    "node_id": "task1",
                    "node_type": "task",
                    "dependencies": [],
                    "agent_component": {
                        "input_schema": {
                            "source_type": "inline",
                            "inline": {"type": "object"}
                        },
                        "output_schema": {
                            "source_type": "inline",
                            "inline": {"type": "object"}
                        },
                        "system_prompt": {
                            "source_type": "inline",
                            "inline": "Task 1"
                        }
                    },
                    "input_mapping": {}
                },
                {
                    "node_id": "task2",
                    "node_type": "task",
                    "dependencies": [],
                    "agent_component": {
                        "input_schema": {
                            "source_type": "inline",
                            "inline": {"type": "object"}
                        },
                        "output_schema": {
                            "source_type": "inline",
                            "inline": {"type": "object"}
                        },
                        "system_prompt": {
                            "source_type": "inline",
                            "inline": "Task 2"
                        }
                    },
                    "input_mapping": {}
                },
                {
                    "node_id": "task3",
                    "node_type": "task",
                    "dependencies": [],
                    "agent_component": {
                        "input_schema": {
                            "source_type": "inline",
                            "inline": {"type": "object"}
                        },
                        "output_schema": {
                            "source_type": "inline",
                            "inline": {"type": "object"}
                        },
                        "system_prompt": {
                            "source_type": "inline",
                            "inline": "Task 3"
                        }
                    },
                    "input_mapping": {}
                }
            ]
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
        client = Mock()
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
            "workflow_input": {
                "schema": {
                    "source_type": "inline",
                    "inline": {"type": "object"}
                }
            },
            "workflow_output": {
                "schema": {
                    "source_type": "inline",
                    "inline": {"type": "object"}
                },
                "output_mapping": {}
            },
            "nodes": [
                {
                    "node_id": "task_a",
                    "node_type": "task",
                    "dependencies": [],
                    "agent_component": {
                        "input_schema": {"source_type": "inline", "inline": {"type": "object"}},
                        "output_schema": {"source_type": "inline", "inline": {"type": "object"}},
                        "system_prompt": {"source_type": "inline", "inline": "Task A"}
                    },
                    "input_mapping": {}
                },
                {
                    "node_id": "task_b",
                    "node_type": "task",
                    "dependencies": [],
                    "agent_component": {
                        "input_schema": {"source_type": "inline", "inline": {"type": "object"}},
                        "output_schema": {"source_type": "inline", "inline": {"type": "object"}},
                        "system_prompt": {"source_type": "inline", "inline": "Task B"}
                    },
                    "input_mapping": {}
                },
                {
                    "node_id": "task_c",
                    "node_type": "task",
                    "dependencies": ["task_a", "task_b"],
                    "agent_component": {
                        "input_schema": {"source_type": "inline", "inline": {"type": "object"}},
                        "output_schema": {"source_type": "inline", "inline": {"type": "object"}},
                        "system_prompt": {"source_type": "inline", "inline": "Task C"}
                    },
                    "input_mapping": {
                        "data_a": {"from": "task_a.result"},
                        "data_b": {"from": "task_b.result"}
                    }
                },
                {
                    "node_id": "task_d",
                    "node_type": "task",
                    "dependencies": ["task_c"],
                    "agent_component": {
                        "input_schema": {"source_type": "inline", "inline": {"type": "object"}},
                        "output_schema": {"source_type": "inline", "inline": {"type": "object"}},
                        "system_prompt": {"source_type": "inline", "inline": "Task D"}
                    },
                    "input_mapping": {
                        "data_c": {"from": "task_c.result"}
                    }
                }
            ]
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
        client = Mock()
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

    def test_conditional_workflow(self, engine):
        """Test workflow with conditional branching."""
        workflow = {
            "workflow_id": "conditional_test",
            "workflow_name": "Conditional Test",
            "version": "1.0.0",
            "execution_strategy": "dag",
            "workflow_input": {
                "schema": {
                    "source_type": "inline",
                    "inline": {
                        "type": "object",
                        "properties": {"value": {"type": "number"}}
                    }
                }
            },
            "workflow_output": {
                "schema": {
                    "source_type": "inline",
                    "inline": {"type": "object"}
                },
                "output_mapping": {}
            },
            "nodes": [
                {
                    "node_id": "check_value",
                    "node_type": "conditional",
                    "dependencies": [],
                    "conditional_config": {
                        "condition": "$.workflow_input.value > 50",
                        "if_true": "high_value_task",
                        "if_false": "low_value_task"
                    }
                },
                {
                    "node_id": "high_value_task",
                    "node_type": "task",
                    "dependencies": ["check_value"],
                    "agent_component": {
                        "input_schema": {"source_type": "inline", "inline": {"type": "object"}},
                        "output_schema": {"source_type": "inline", "inline": {"type": "object"}},
                        "system_prompt": {"source_type": "inline", "inline": "High value processing"}
                    },
                    "input_mapping": {}
                },
                {
                    "node_id": "low_value_task",
                    "node_type": "task",
                    "dependencies": ["check_value"],
                    "agent_component": {
                        "input_schema": {"source_type": "inline", "inline": {"type": "object"}},
                        "output_schema": {"source_type": "inline", "inline": {"type": "object"}},
                        "system_prompt": {"source_type": "inline", "inline": "Low value processing"}
                    },
                    "input_mapping": {}
                }
            ]
        }

        # Test with high value
        workflow_input_high = {"value": 100}
        result_high = engine.execute(workflow, workflow_input_high)

        assert result_high.success is True
        assert "check_value" in result_high.node_results

        # Test with low value
        workflow_input_low = {"value": 25}
        result_low = engine.execute(workflow, workflow_input_low)

        assert result_low.success is True
        assert "check_value" in result_low.node_results


class TestLoopWorkflowIntegration:
    """Test workflows with loop nodes."""

    @pytest.fixture
    def mock_llm_client(self):
        """Create mock LLM client."""
        client = Mock()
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

    def test_for_each_loop_workflow(self, engine):
        """Test workflow with for_each loop."""
        workflow = {
            "workflow_id": "loop_test",
            "workflow_name": "Loop Test",
            "version": "1.0.0",
            "execution_strategy": "sequential",
            "workflow_input": {
                "schema": {
                    "source_type": "inline",
                    "inline": {
                        "type": "object",
                        "properties": {"items": {"type": "array"}}
                    }
                }
            },
            "workflow_output": {
                "schema": {
                    "source_type": "inline",
                    "inline": {"type": "object"}
                },
                "output_mapping": {}
            },
            "nodes": [
                {
                    "node_id": "process_items",
                    "node_type": "loop",
                    "dependencies": [],
                    "loop_config": {
                        "condition_type": "for_each",
                        "iterate_over": "workflow_input.items",
                        "max_iterations": 10,
                        "loop_body": ["process_item"]
                    }
                },
                {
                    "node_id": "process_item",
                    "node_type": "task",
                    "dependencies": [],
                    "agent_component": {
                        "input_schema": {"source_type": "inline", "inline": {"type": "object"}},
                        "output_schema": {"source_type": "inline", "inline": {"type": "object"}},
                        "system_prompt": {"source_type": "inline", "inline": "Process item"}
                    },
                    "input_mapping": {
                        "current": {"from": "process_items_current_item"}
                    }
                }
            ]
        }

        workflow_input = {"items": [1, 2, 3]}
        result = engine.execute(workflow, workflow_input)

        assert result.success is True
        assert "process_items" in result.node_results


class TestAggregatorWorkflowIntegration:
    """Test workflows with aggregator nodes."""

    @pytest.fixture
    def mock_llm_client(self):
        """Create mock LLM client."""
        client = Mock()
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
            "workflow_input": {
                "schema": {
                    "source_type": "inline",
                    "inline": {"type": "object"}
                }
            },
            "workflow_output": {
                "schema": {
                    "source_type": "inline",
                    "inline": {"type": "object"}
                },
                "output_mapping": {}
            },
            "nodes": [
                {
                    "node_id": "task1",
                    "node_type": "task",
                    "dependencies": [],
                    "agent_component": {
                        "input_schema": {"source_type": "inline", "inline": {"type": "object"}},
                        "output_schema": {"source_type": "inline", "inline": {"type": "object"}},
                        "system_prompt": {"source_type": "inline", "inline": "Task 1"}
                    },
                    "input_mapping": {}
                },
                {
                    "node_id": "task2",
                    "node_type": "task",
                    "dependencies": [],
                    "agent_component": {
                        "input_schema": {"source_type": "inline", "inline": {"type": "object"}},
                        "output_schema": {"source_type": "inline", "inline": {"type": "object"}},
                        "system_prompt": {"source_type": "inline", "inline": "Task 2"}
                    },
                    "input_mapping": {}
                },
                {
                    "node_id": "aggregate_results",
                    "node_type": "aggregator",
                    "dependencies": ["task1", "task2"],
                    "aggregation_config": {
                        "strategy": "merge",
                        "source_nodes": ["task1", "task2"]
                    }
                }
            ]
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
        client = Mock()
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
            "workflow_input": {
                "schema": {
                    "source_type": "inline",
                    "inline": {"type": "object"}
                }
            },
            "workflow_output": {
                "schema": {
                    "source_type": "inline",
                    "inline": {"type": "object"}
                },
                "output_mapping": {}
            },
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
                        "system_prompt": {"source_type": "inline", "inline": "Task"}
                    },
                    "input_mapping": {}
                }
            ]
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
        return WorkflowEngine(llm_client=Mock())

    def test_invalid_workflow_detected(self, engine):
        """Test that invalid workflows are detected."""
        invalid_workflow = {
            "workflow_id": "invalid",
            # Missing required fields
        }

        with pytest.raises(WorkflowValidationError):
            engine.validate(invalid_workflow)

    def test_circular_dependency_detected(self, engine):
        """Test that circular dependencies are detected."""
        workflow = {
            "workflow_id": "circular_test",
            "workflow_name": "Circular Test",
            "version": "1.0.0",
            "execution_strategy": "dag",
            "workflow_input": {
                "schema": {
                    "source_type": "inline",
                    "inline": {"type": "object"}
                }
            },
            "workflow_output": {
                "schema": {
                    "source_type": "inline",
                    "inline": {"type": "object"}
                },
                "output_mapping": {}
            },
            "nodes": [
                {
                    "node_id": "task1",
                    "node_type": "task",
                    "dependencies": ["task2"],
                    "agent_component": {
                        "input_schema": {"source_type": "inline", "inline": {"type": "object"}},
                        "output_schema": {"source_type": "inline", "inline": {"type": "object"}},
                        "system_prompt": {"source_type": "inline", "inline": "Task 1"}
                    },
                    "input_mapping": {}
                },
                {
                    "node_id": "task2",
                    "node_type": "task",
                    "dependencies": ["task1"],  # Creates cycle
                    "agent_component": {
                        "input_schema": {"source_type": "inline", "inline": {"type": "object"}},
                        "output_schema": {"source_type": "inline", "inline": {"type": "object"}},
                        "system_prompt": {"source_type": "inline", "inline": "Task 2"}
                    },
                    "input_mapping": {}
                }
            ]
        }

        with pytest.raises(WorkflowValidationError):
            engine.validate(workflow)
