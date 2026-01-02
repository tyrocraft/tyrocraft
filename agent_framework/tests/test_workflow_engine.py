"""Tests for WorkflowEngine class."""

import json

import tempfile

from pathlib import Path

from unittest.mock import Mock, patch

import pytest

from agent_framework.core.workflow_engine import WorkflowEngine, WorkflowExecutionResult

from agent_framework.core.schema_loader import SchemaLoader

from agent_framework.core.prompt_loader import PromptLoader

from agent_framework.core.workflow_exceptions import (
    WorkflowValidationError,
    WorkflowTimeoutError,
)


class TestWorkflowEngineSetup:
    """Test suite for WorkflowEngine setup."""

    @pytest.fixture
    def temp_dirs(self):
        """Create temporary directories for schemas and prompts."""

        with tempfile.TemporaryDirectory() as tmpdir:
            schema_dir = Path(tmpdir) / "schemas"

            prompt_dir = Path(tmpdir) / "prompts"

            schema_dir.mkdir()

            prompt_dir.mkdir()

            # Create workflow definition schema

            workflow_schema = {
                "$schema": "http://json-schema.org/draft-07/schema#",
                "type": "object",
                "required": ["workflow_id", "workflow_name", "version", "nodes"],
                "properties": {
                    "workflow_id": {"type": "string"},
                    "workflow_name": {"type": "string"},
                    "version": {"type": "string"},
                    "execution_strategy": {"type": "string"},
                    "workflow_input": {"type": "object"},
                    "workflow_output": {"type": "object"},
                    "nodes": {"type": "array"},
                },
            }

            with open(schema_dir / "workflow_definition_schema.json", "w") as f:
                json.dump(workflow_schema, f)

            yield str(schema_dir), str(prompt_dir)

    def test_initialization_defaults(self, temp_dirs):
        """Test initialization with default parameters."""

        schema_dir, prompt_dir = temp_dirs

        engine = WorkflowEngine(
            schema_directory=schema_dir, prompt_directory=prompt_dir
        )

        assert engine._max_parallel == 10

        assert engine._default_timeout_seconds == 300.0

        assert engine._llm_client is None

    def test_initialization_custom(self, temp_dirs):
        """Test initialization with custom parameters."""

        schema_dir, prompt_dir = temp_dirs

        mock_llm = Mock()

        engine = WorkflowEngine(
            schema_directory=schema_dir,
            prompt_directory=prompt_dir,
            llm_client=mock_llm,
            max_parallel=5,
            default_timeout_seconds=120.0,
        )

        assert engine._max_parallel == 5

        assert engine._default_timeout_seconds == 120.0

        assert engine._llm_client == mock_llm

    def test_initialization_with_loaders(self, temp_dirs):
        """Test initialization with existing loaders."""

        schema_dir, prompt_dir = temp_dirs

        schema_loader = SchemaLoader(schema_dir)

        prompt_loader = PromptLoader(prompt_dir)

        engine = WorkflowEngine(
            schema_loader=schema_loader, prompt_loader=prompt_loader
        )

        assert engine._schema_loader == schema_loader

        assert engine._prompt_loader == prompt_loader


class TestWorkflowEngineValidation:
    """Test suite for workflow validation."""

    @pytest.fixture
    def engine(self, temp_dirs):
        """Create engine with temp directories."""

        schema_dir, prompt_dir = temp_dirs

        return WorkflowEngine(schema_directory=schema_dir, prompt_directory=prompt_dir)

    @pytest.fixture
    def temp_dirs(self):
        """Create temporary directories."""

        with tempfile.TemporaryDirectory() as tmpdir:
            schema_dir = Path(tmpdir) / "schemas"

            prompt_dir = Path(tmpdir) / "prompts"

            schema_dir.mkdir()

            prompt_dir.mkdir()

            workflow_schema = {
                "$schema": "http://json-schema.org/draft-07/schema#",
                "type": "object",
                "required": ["workflow_id", "workflow_name", "version", "nodes"],
                "properties": {
                    "workflow_id": {"type": "string"},
                    "workflow_name": {"type": "string"},
                    "version": {"type": "string"},
                    "execution_strategy": {"type": "string"},
                    "workflow_input": {"type": "object"},
                    "workflow_output": {"type": "object"},
                    "nodes": {"type": "array"},
                },
            }

            with open(schema_dir / "workflow_definition_schema.json", "w") as f:
                json.dump(workflow_schema, f)

            yield str(schema_dir), str(prompt_dir)

    @pytest.fixture
    def valid_workflow(self):
        """Create a valid workflow definition."""

        return {
            "workflow_id": "test_workflow",
            "workflow_name": "Test Workflow",
            "version": "1.0.0",
            "execution_strategy": "sequential",
            "workflow_input": {"schema": {"source_type": "inline", "inline": {}}},
            "workflow_output": {"schema": {"source_type": "inline", "inline": {}}},
            "nodes": [{"node_id": "step_1", "node_type": "task", "dependencies": []}],
        }

    def test_validate_valid_workflow(self, engine, valid_workflow):
        """Test validating a valid workflow."""

        is_valid, errors = engine.validate(valid_workflow)

        assert is_valid

        assert errors == []

    def test_validate_invalid_workflow(self, engine):
        """Test validating an invalid workflow."""

        invalid_workflow = {
            "workflow_id": "test"
            # Missing required fields
        }

        is_valid, errors = engine.validate(invalid_workflow)

        assert not is_valid

        assert len(errors) > 0


class TestWorkflowEngineExecutionPlan:
    """Test suite for execution planning."""

    @pytest.fixture
    def engine(self, temp_dirs):
        """Create engine with temp directories."""

        schema_dir, prompt_dir = temp_dirs

        return WorkflowEngine(schema_directory=schema_dir, prompt_directory=prompt_dir)

    @pytest.fixture
    def temp_dirs(self):
        """Create temporary directories."""

        with tempfile.TemporaryDirectory() as tmpdir:
            schema_dir = Path(tmpdir) / "schemas"

            prompt_dir = Path(tmpdir) / "prompts"

            schema_dir.mkdir()

            prompt_dir.mkdir()

            workflow_schema = {
                "$schema": "http://json-schema.org/draft-07/schema#",
                "type": "object",
                "required": ["workflow_id", "workflow_name", "version", "nodes"],
                "properties": {
                    "workflow_id": {"type": "string"},
                    "workflow_name": {"type": "string"},
                    "version": {"type": "string"},
                    "execution_strategy": {"type": "string"},
                    "workflow_input": {"type": "object"},
                    "workflow_output": {"type": "object"},
                    "nodes": {"type": "array"},
                },
            }

            with open(schema_dir / "workflow_definition_schema.json", "w") as f:
                json.dump(workflow_schema, f)

            yield str(schema_dir), str(prompt_dir)

    def test_get_execution_plan_valid(self, engine):
        """Test getting execution plan for valid workflow."""

        workflow = {
            "workflow_id": "test",
            "workflow_name": "Test",
            "version": "1.0.0",
            "execution_strategy": "dag",
            "workflow_input": {"schema": {"source_type": "inline", "inline": {}}},
            "workflow_output": {"schema": {"source_type": "inline", "inline": {}}},
            "nodes": [
                {"node_id": "a", "node_type": "task", "dependencies": []},
                {"node_id": "b", "node_type": "task", "dependencies": ["a"]},
                {"node_id": "c", "node_type": "task", "dependencies": ["a"]},
                {"node_id": "d", "node_type": "task", "dependencies": ["b", "c"]},
            ],
        }

        plan = engine.get_execution_plan(workflow)

        assert plan["valid"]

        assert plan["workflow_id"] == "test"

        assert plan["execution_strategy"] == "dag"

        assert plan["total_nodes"] == 4

        assert plan["execution_order"][0] == "a"

        assert plan["execution_order"][-1] == "d"

        assert plan["root_nodes"] == ["a"]

        assert plan["leaf_nodes"] == ["d"]

    def test_get_execution_plan_invalid(self, engine):
        """Test getting execution plan for invalid workflow."""

        invalid_workflow = {
            "workflow_id": "test"
            # Missing required fields
        }

        plan = engine.get_execution_plan(invalid_workflow)

        assert not plan["valid"]

        assert len(plan["errors"]) > 0


class TestWorkflowEngineExecution:
    """Test suite for workflow execution."""

    @pytest.fixture
    def temp_dirs(self):
        """Create temporary directories with full configuration."""

        with tempfile.TemporaryDirectory() as tmpdir:
            schema_dir = Path(tmpdir) / "schemas"

            prompt_dir = Path(tmpdir) / "prompts"

            schema_dir.mkdir()

            prompt_dir.mkdir()

            # Create workflow schema

            workflow_schema = {
                "$schema": "http://json-schema.org/draft-07/schema#",
                "type": "object",
                "required": ["workflow_id", "workflow_name", "version", "nodes"],
                "properties": {
                    "workflow_id": {"type": "string"},
                    "workflow_name": {"type": "string"},
                    "version": {"type": "string"},
                    "execution_strategy": {"type": "string"},
                    "workflow_input": {"type": "object"},
                    "workflow_output": {"type": "object"},
                    "nodes": {"type": "array"},
                },
            }

            with open(schema_dir / "workflow_definition_schema.json", "w") as f:
                json.dump(workflow_schema, f)

            # Create task schemas

            input_schema = {
                "type": "object",
                "properties": {"text": {"type": "string"}},
            }

            output_schema = {
                "type": "object",
                "properties": {"result": {"type": "string"}},
            }

            with open(schema_dir / "task_input.json", "w") as f:
                json.dump(input_schema, f)

            with open(schema_dir / "task_output.json", "w") as f:
                json.dump(output_schema, f)

            # Create prompt

            task_dir = prompt_dir / "task"

            task_dir.mkdir()

            with open(task_dir / "system.md", "w") as f:
                f.write("Process the input.")

            yield str(schema_dir), str(prompt_dir)

    @pytest.fixture
    def mock_llm_client(self):
        """Create mock LLM client."""

        client = Mock()

        response = Mock()

        response.choices = [Mock()]

        response.choices[0].message.content = json.dumps({"result": "processed"})

        response.usage = Mock()

        response.usage.total_tokens = 100

        client.chat.completions.create.return_value = response

        return client

    @pytest.fixture
    def engine(self, temp_dirs, mock_llm_client):
        """Create engine with temp directories and mock LLM."""

        schema_dir, prompt_dir = temp_dirs

        return WorkflowEngine(
            schema_directory=schema_dir,
            prompt_directory=prompt_dir,
            llm_client=mock_llm_client,
        )

    def test_execute_single_task(self, engine):
        """Test executing a single task workflow."""

        workflow = {
            "workflow_id": "single_task",
            "workflow_name": "Single Task",
            "version": "1.0.0",
            "execution_strategy": "single_task",
            "workflow_input": {"schema": {"source_type": "inline", "inline": {}}},
            "workflow_output": {"schema": {"source_type": "inline", "inline": {}}},
            "nodes": [
                {
                    "node_id": "task_1",
                    "node_type": "task",
                    "dependencies": [],
                    "input_mapping": {},
                    "output_mapping": {"is_workflow_output": True},
                    "agent_component": {
                        "input_schema": {
                            "source_type": "inline",
                            "inline": {"type": "object"},
                        },
                        "output_schema": {
                            "source_type": "inline",
                            "inline": {"type": "object"},
                        },
                        "system_prompt": {
                            "source_type": "inline",
                            "inline": "Process.",
                        },
                    },
                }
            ],
        }

        result = engine.execute(workflow, {})

        assert isinstance(result, WorkflowExecutionResult)

        assert result.workflow_id == "single_task"

        assert result.success

        assert result.nodes_executed == 1

    def test_execute_sequential_workflow(self, engine):
        """Test executing a sequential workflow."""

        workflow = {
            "workflow_id": "sequential",
            "workflow_name": "Sequential",
            "version": "1.0.0",
            "execution_strategy": "sequential",
            "workflow_input": {"schema": {"source_type": "inline", "inline": {}}},
            "workflow_output": {"schema": {"source_type": "inline", "inline": {}}},
            "nodes": [
                {
                    "node_id": "step_1",
                    "node_type": "task",
                    "dependencies": [],
                    "agent_component": {
                        "input_schema": {
                            "source_type": "inline",
                            "inline": {"type": "object"},
                        },
                        "output_schema": {
                            "source_type": "inline",
                            "inline": {"type": "object"},
                        },
                        "system_prompt": {"source_type": "inline", "inline": "Step 1."},
                    },
                },
                {
                    "node_id": "step_2",
                    "node_type": "task",
                    "dependencies": ["step_1"],
                    "output_mapping": {"is_workflow_output": True},
                    "agent_component": {
                        "input_schema": {
                            "source_type": "inline",
                            "inline": {"type": "object"},
                        },
                        "output_schema": {
                            "source_type": "inline",
                            "inline": {"type": "object"},
                        },
                        "system_prompt": {"source_type": "inline", "inline": "Step 2."},
                    },
                },
            ],
        }

        result = engine.execute(workflow, {})

        assert result.success

        assert result.nodes_executed == 2

    def test_execute_invalid_workflow(self, engine):
        """Test executing an invalid workflow."""

        invalid_workflow = {
            "workflow_id": "invalid"
            # Missing required fields
        }

        result = engine.execute(invalid_workflow, {})

        assert not result.success

        assert "validation" in result.error.lower() or "missing" in result.error.lower()


class TestWorkflowEngineCustomAggregator:
    """Test suite for custom aggregator registration."""

    @pytest.fixture
    def engine(self, temp_dirs):
        """Create engine with temp directories."""

        schema_dir, prompt_dir = temp_dirs

        return WorkflowEngine(schema_directory=schema_dir, prompt_directory=prompt_dir)

    @pytest.fixture
    def temp_dirs(self):
        """Create temporary directories."""

        with tempfile.TemporaryDirectory() as tmpdir:
            schema_dir = Path(tmpdir) / "schemas"

            prompt_dir = Path(tmpdir) / "prompts"

            schema_dir.mkdir()

            prompt_dir.mkdir()

            workflow_schema = {
                "$schema": "http://json-schema.org/draft-07/schema#",
                "type": "object",
                "required": ["workflow_id", "workflow_name", "version", "nodes"],
                "properties": {
                    "workflow_id": {"type": "string"},
                    "workflow_name": {"type": "string"},
                    "version": {"type": "string"},
                    "nodes": {"type": "array"},
                },
            }

            with open(schema_dir / "workflow_definition_schema.json", "w") as f:
                json.dump(workflow_schema, f)

            yield str(schema_dir), str(prompt_dir)

    def test_register_custom_aggregator(self, engine):
        """Test registering a custom aggregator."""

        def my_aggregator(results):
            return {"combined": len(results)}

        engine.register_custom_aggregator("my_aggregator", my_aggregator)

        # Verify it's registered in the result aggregator

        assert "my_aggregator" in engine._result_aggregator._custom_aggregators


class TestWorkflowEngineLLMClient:
    """Test suite for LLM client management."""

    @pytest.fixture
    def engine(self, temp_dirs):
        """Create engine with temp directories."""

        schema_dir, prompt_dir = temp_dirs

        return WorkflowEngine(schema_directory=schema_dir, prompt_directory=prompt_dir)

    @pytest.fixture
    def temp_dirs(self):
        """Create temporary directories."""

        with tempfile.TemporaryDirectory() as tmpdir:
            schema_dir = Path(tmpdir) / "schemas"

            prompt_dir = Path(tmpdir) / "prompts"

            schema_dir.mkdir()

            prompt_dir.mkdir()

            workflow_schema = {
                "$schema": "http://json-schema.org/draft-07/schema#",
                "type": "object",
                "required": ["workflow_id", "workflow_name", "version", "nodes"],
                "properties": {
                    "workflow_id": {"type": "string"},
                    "workflow_name": {"type": "string"},
                    "version": {"type": "string"},
                    "nodes": {"type": "array"},
                },
            }

            with open(schema_dir / "workflow_definition_schema.json", "w") as f:
                json.dump(workflow_schema, f)

            yield str(schema_dir), str(prompt_dir)

    def test_set_llm_client(self, engine):
        """Test setting LLM client after initialization."""

        mock_client = Mock()

        engine.set_llm_client(mock_client)

        assert engine._llm_client == mock_client


class TestWorkflowExecutionResult:
    """Test suite for WorkflowExecutionResult dataclass."""

    def test_default_values(self):
        """Test default values in result."""

        result = WorkflowExecutionResult(workflow_id="test")

        assert result.workflow_id == "test"

        assert result.success

        assert result.output == {}

        assert result.error is None

        assert result.execution_time_ms == 0.0

        assert result.node_results == {}

        assert result.nodes_executed == 0

        assert result.nodes_failed == 0

        assert result.metadata == {}

    def test_custom_values(self):
        """Test custom values in result."""

        result = WorkflowExecutionResult(
            workflow_id="custom",
            success=False,
            error="Something failed",
            nodes_failed=2,
        )

        assert not result.success

        assert result.error == "Something failed"

        assert result.nodes_failed == 2


class TestGlobalConfiguration:
    """Test suite for global configuration support."""

    @pytest.fixture
    def temp_dirs(self):
        """Create temporary directories with full configuration."""
        with tempfile.TemporaryDirectory() as tmpdir:
            schema_dir = Path(tmpdir) / "schemas"
            prompt_dir = Path(tmpdir) / "prompts"
            schema_dir.mkdir()
            prompt_dir.mkdir()

            # Create workflow schema
            workflow_schema = {
                "$schema": "http://json-schema.org/draft-07/schema#",
                "type": "object",
                "required": ["workflow_id", "workflow_name", "version", "nodes"],
                "properties": {
                    "workflow_id": {"type": "string"},
                    "workflow_name": {"type": "string"},
                    "version": {"type": "string"},
                    "execution_strategy": {"type": "string"},
                    "workflow_input": {"type": "object"},
                    "workflow_output": {"type": "object"},
                    "nodes": {"type": "array"},
                    "global_config": {"type": "object"},
                },
            }

            with open(schema_dir / "workflow_definition_schema.json", "w") as f:
                json.dump(workflow_schema, f)

            # Create task schemas
            input_schema = {
                "type": "object",
                "properties": {"text": {"type": "string"}},
            }

            output_schema = {
                "type": "object",
                "properties": {"result": {"type": "string"}},
            }

            with open(schema_dir / "task_input.json", "w") as f:
                json.dump(input_schema, f)

            with open(schema_dir / "task_output.json", "w") as f:
                json.dump(output_schema, f)

            # Create prompt
            task_dir = prompt_dir / "task"
            task_dir.mkdir()

            with open(task_dir / "system.md", "w") as f:
                f.write("Process the input.")

            yield str(schema_dir), str(prompt_dir)

    @pytest.fixture
    def mock_llm_client(self):
        """Create mock LLM client."""
        client = Mock()
        response = Mock()
        response.choices = [Mock()]
        response.choices[0].message.content = json.dumps({"result": "processed"})
        response.usage = Mock()
        response.usage.total_tokens = 100
        client.chat.completions.create.return_value = response
        return client

    def test_global_config_max_parallel_nodes(self, temp_dirs):
        """Test that max_parallel_nodes in global_config overrides constructor."""
        schema_dir, prompt_dir = temp_dirs

        # Create engine with default max_parallel
        engine = WorkflowEngine(
            schema_directory=schema_dir,
            prompt_directory=prompt_dir,
            max_parallel=5,
        )

        assert engine._max_parallel == 5

        # Execute workflow with global_config.max_parallel_nodes
        workflow = {
            "workflow_id": "test_parallel",
            "workflow_name": "Test Parallel",
            "version": "1.0.0",
            "execution_strategy": "sequential",
            "global_config": {
                "max_parallel_nodes": 15,
            },
            "workflow_input": {"schema": {"source_type": "inline", "inline": {}}},
            "workflow_output": {"schema": {"source_type": "inline", "inline": {}}},
            "nodes": [
                {
                    "node_id": "task1",
                    "node_type": "task",
                    "dependencies": [],
                    "agent_component": {
                        "input_schema": {"source_type": "file", "file_path": "task_input.json"},
                        "output_schema": {"source_type": "file", "file_path": "task_output.json"},
                        "system_prompt": {"source_type": "file", "file_path": "task/system.md"},
                    },
                    "input_mapping": {},
                }
            ],
        }

        workflow_input = {"text": "test"}

        # Initialize execution (this should update max_parallel)
        engine._validate_workflow(workflow)
        engine._initialize_execution(workflow, workflow_input)

        # Verify max_parallel was updated from global_config
        assert engine._max_parallel == 15

    def test_global_config_workflow_timeout(self, temp_dirs, mock_llm_client):
        """Test that workflow_timeout in global_config is used."""
        schema_dir, prompt_dir = temp_dirs

        engine = WorkflowEngine(
            schema_directory=schema_dir,
            prompt_directory=prompt_dir,
            llm_client=mock_llm_client,
            default_timeout_seconds=300.0,
        )

        workflow = {
            "workflow_id": "test_timeout",
            "workflow_name": "Test Timeout",
            "version": "1.0.0",
            "execution_strategy": "sequential",
            "global_config": {
                "workflow_timeout": {
                    "timeout_seconds": 120.0,
                }
            },
            "workflow_input": {"schema": {"source_type": "inline", "inline": {}}},
            "workflow_output": {"schema": {"source_type": "inline", "inline": {}}},
            "nodes": [
                {
                    "node_id": "task1",
                    "node_type": "task",
                    "dependencies": [],
                    "agent_component": {
                        "input_schema": {"source_type": "file", "file_path": "task_input.json"},
                        "output_schema": {"source_type": "file", "file_path": "task_output.json"},
                        "system_prompt": {"source_type": "file", "file_path": "task/system.md"},
                    },
                    "input_mapping": {},
                }
            ],
        }

        workflow_input = {"text": "test"}

        # Execute workflow - should use the timeout from global_config
        result = engine.execute(workflow, workflow_input)

        assert result.success

    def test_global_config_default_execution_config(self, temp_dirs, mock_llm_client):
        """Test that default_execution_config applies to nodes."""
        schema_dir, prompt_dir = temp_dirs

        engine = WorkflowEngine(
            schema_directory=schema_dir,
            prompt_directory=prompt_dir,
            llm_client=mock_llm_client,
        )

        workflow = {
            "workflow_id": "test_exec_config",
            "workflow_name": "Test Execution Config",
            "version": "1.0.0",
            "execution_strategy": "sequential",
            "global_config": {
                "default_execution_config": {
                    "temperature": 0.7,
                    "max_tokens": 1000,
                }
            },
            "workflow_input": {"schema": {"source_type": "inline", "inline": {}}},
            "workflow_output": {"schema": {"source_type": "inline", "inline": {}}},
            "nodes": [
                {
                    "node_id": "task1",
                    "node_type": "task",
                    "dependencies": [],
                    "agent_component": {
                        "input_schema": {"source_type": "file", "file_path": "task_input.json"},
                        "output_schema": {"source_type": "file", "file_path": "task_output.json"},
                        "system_prompt": {"source_type": "file", "file_path": "task/system.md"},
                    },
                    "input_mapping": {},
                }
            ],
        }

        workflow_input = {"text": "test"}
        result = engine.execute(workflow, workflow_input)

        assert result.success

    def test_global_config_default_model_requirements(self, temp_dirs, mock_llm_client):
        """Test that default_model_requirements applies to nodes."""
        schema_dir, prompt_dir = temp_dirs

        engine = WorkflowEngine(
            schema_directory=schema_dir,
            prompt_directory=prompt_dir,
            llm_client=mock_llm_client,
        )

        workflow = {
            "workflow_id": "test_model_reqs",
            "workflow_name": "Test Model Requirements",
            "version": "1.0.0",
            "execution_strategy": "sequential",
            "global_config": {
                "default_model_requirements": {
                    "suggested_model": "gpt-4",
                    "required_capabilities": ["reasoning", "json_output"],
                }
            },
            "workflow_input": {"schema": {"source_type": "inline", "inline": {}}},
            "workflow_output": {"schema": {"source_type": "inline", "inline": {}}},
            "nodes": [
                {
                    "node_id": "task1",
                    "node_type": "task",
                    "dependencies": [],
                    "agent_component": {
                        "input_schema": {"source_type": "file", "file_path": "task_input.json"},
                        "output_schema": {"source_type": "file", "file_path": "task_output.json"},
                        "system_prompt": {"source_type": "file", "file_path": "task/system.md"},
                    },
                    "input_mapping": {},
                }
            ],
        }

        workflow_input = {"text": "test"}
        result = engine.execute(workflow, workflow_input)

        assert result.success

    def test_global_config_default_error_handling(self, temp_dirs, mock_llm_client):
        """Test that default_error_handling applies to nodes."""
        schema_dir, prompt_dir = temp_dirs

        engine = WorkflowEngine(
            schema_directory=schema_dir,
            prompt_directory=prompt_dir,
            llm_client=mock_llm_client,
        )

        workflow = {
            "workflow_id": "test_error_handling",
            "workflow_name": "Test Error Handling",
            "version": "1.0.0",
            "execution_strategy": "sequential",
            "global_config": {
                "default_error_handling": {
                    "strategy": "retry",
                    "max_retries": 5,
                }
            },
            "workflow_input": {"schema": {"source_type": "inline", "inline": {}}},
            "workflow_output": {"schema": {"source_type": "inline", "inline": {}}},
            "nodes": [
                {
                    "node_id": "task1",
                    "node_type": "task",
                    "dependencies": [],
                    "agent_component": {
                        "input_schema": {"source_type": "file", "file_path": "task_input.json"},
                        "output_schema": {"source_type": "file", "file_path": "task_output.json"},
                        "system_prompt": {"source_type": "file", "file_path": "task/system.md"},
                    },
                    "input_mapping": {},
                }
            ],
        }

        workflow_input = {"text": "test"}
        result = engine.execute(workflow, workflow_input)

        assert result.success

    def test_global_config_preserve_intermediate_outputs(self, temp_dirs, mock_llm_client):
        """Test that preserve_intermediate_outputs flag is recognized."""
        schema_dir, prompt_dir = temp_dirs

        engine = WorkflowEngine(
            schema_directory=schema_dir,
            prompt_directory=prompt_dir,
            llm_client=mock_llm_client,
        )

        workflow = {
            "workflow_id": "test_preserve",
            "workflow_name": "Test Preserve Outputs",
            "version": "1.0.0",
            "execution_strategy": "sequential",
            "global_config": {
                "preserve_intermediate_outputs": True,
            },
            "workflow_input": {"schema": {"source_type": "inline", "inline": {}}},
            "workflow_output": {"schema": {"source_type": "inline", "inline": {}}},
            "nodes": [
                {
                    "node_id": "task1",
                    "node_type": "task",
                    "dependencies": [],
                    "agent_component": {
                        "input_schema": {"source_type": "file", "file_path": "task_input.json"},
                        "output_schema": {"source_type": "file", "file_path": "task_output.json"},
                        "system_prompt": {"source_type": "file", "file_path": "task/system.md"},
                    },
                    "input_mapping": {},
                }
            ],
        }

        workflow_input = {"text": "test"}
        result = engine.execute(workflow, workflow_input)

        assert result.success

    def test_node_config_overrides_global_config(self, temp_dirs, mock_llm_client):
        """Test that node-level config overrides global config."""
        schema_dir, prompt_dir = temp_dirs

        engine = WorkflowEngine(
            schema_directory=schema_dir,
            prompt_directory=prompt_dir,
            llm_client=mock_llm_client,
        )

        workflow = {
            "workflow_id": "test_override",
            "workflow_name": "Test Config Override",
            "version": "1.0.0",
            "execution_strategy": "sequential",
            "global_config": {
                "default_execution_config": {
                    "temperature": 0.7,
                    "max_tokens": 1000,
                },
                "default_model_requirements": {
                    "suggested_model": "gpt-4",
                }
            },
            "workflow_input": {"schema": {"source_type": "inline", "inline": {}}},
            "workflow_output": {"schema": {"source_type": "inline", "inline": {}}},
            "nodes": [
                {
                    "node_id": "task1",
                    "node_type": "task",
                    "dependencies": [],
                    "agent_component": {
                        "input_schema": {"source_type": "file", "file_path": "task_input.json"},
                        "output_schema": {"source_type": "file", "file_path": "task_output.json"},
                        "system_prompt": {"source_type": "file", "file_path": "task/system.md"},
                        "execution_config": {
                            "temperature": 0.9,  # Override global default
                        },
                        "model_requirements": {
                            "suggested_model": "gpt-3.5-turbo",  # Override global default
                        }
                    },
                    "input_mapping": {},
                }
            ],
        }

        workflow_input = {"text": "test"}
        result = engine.execute(workflow, workflow_input)

        assert result.success


class TestInheritedConstraints:
    """Test suite for inherited constraints support."""

    @pytest.fixture
    def temp_dirs(self):
        """Create temporary directories with full configuration."""
        with tempfile.TemporaryDirectory() as tmpdir:
            schema_dir = Path(tmpdir) / "schemas"
            prompt_dir = Path(tmpdir) / "prompts"
            schema_dir.mkdir()
            prompt_dir.mkdir()

            # Create workflow schema
            workflow_schema = {
                "$schema": "http://json-schema.org/draft-07/schema#",
                "type": "object",
                "required": ["workflow_id", "workflow_name", "version", "nodes"],
                "properties": {
                    "workflow_id": {"type": "string"},
                    "workflow_name": {"type": "string"},
                    "version": {"type": "string"},
                    "execution_strategy": {"type": "string"},
                    "workflow_input": {"type": "object"},
                    "workflow_output": {"type": "object"},
                    "nodes": {"type": "array"},
                    "inherited_constraints": {"type": "object"},
                },
            }

            with open(schema_dir / "workflow_definition_schema.json", "w") as f:
                json.dump(workflow_schema, f)

            # Create task schemas
            input_schema = {
                "type": "object",
                "properties": {"text": {"type": "string"}},
            }

            output_schema = {
                "type": "object",
                "properties": {"result": {"type": "string"}},
            }

            with open(schema_dir / "task_input.json", "w") as f:
                json.dump(input_schema, f)

            with open(schema_dir / "task_output.json", "w") as f:
                json.dump(output_schema, f)

            # Create prompt
            task_dir = prompt_dir / "task"
            task_dir.mkdir()

            with open(task_dir / "system.md", "w") as f:
                f.write("Process the input.")

            yield str(schema_dir), str(prompt_dir)

    @pytest.fixture
    def mock_llm_client(self):
        """Create mock LLM client."""
        client = Mock()
        response = Mock()
        response.choices = [Mock()]
        response.choices[0].message.content = json.dumps({"result": "processed"})
        response.usage = Mock()
        response.usage.total_tokens = 100
        client.chat.completions.create.return_value = response
        return client

    def test_inherited_constraints_tracking(self, temp_dirs, mock_llm_client):
        """Test that inherited_constraints are tracked in WorkflowEngine."""
        schema_dir, prompt_dir = temp_dirs

        engine = WorkflowEngine(
            schema_directory=schema_dir,
            prompt_directory=prompt_dir,
            llm_client=mock_llm_client,
        )

        workflow = {
            "workflow_id": "test_constraints",
            "workflow_name": "Test Constraints",
            "version": "1.0.0",
            "execution_strategy": "sequential",
            "inherited_constraints": {
                "domain": "technical",
                "tone": "formal",
                "audience": "developers",
                "token_budget": "moderate",
                "error_tolerance": "low",
                "other_constraints": [
                    "max_node_execution_time_seconds: 30",
                    "maintain consistency across outputs",
                ],
            },
            "workflow_input": {"schema": {"source_type": "inline", "inline": {}}},
            "workflow_output": {"schema": {"source_type": "inline", "inline": {}}},
            "nodes": [
                {
                    "node_id": "task1",
                    "node_type": "task",
                    "dependencies": [],
                    "agent_component": {
                        "input_schema": {"source_type": "file", "file_path": "task_input.json"},
                        "output_schema": {"source_type": "file", "file_path": "task_output.json"},
                        "system_prompt": {"source_type": "file", "file_path": "task/system.md"},
                    },
                    "input_mapping": {},
                }
            ],
        }

        workflow_input = {"text": "test"}

        # Initialize execution
        engine._validate_workflow(workflow)
        engine._initialize_execution(workflow, workflow_input)

        # Verify constraints were stored
        assert engine._inherited_constraints == workflow["inherited_constraints"]
        assert engine._inherited_constraints["domain"] == "technical"
        assert engine._inherited_constraints["tone"] == "formal"

    def test_inherited_constraints_passed_to_node_executor(self, temp_dirs, mock_llm_client):
        """Test that inherited_constraints are passed to NodeExecutor."""
        schema_dir, prompt_dir = temp_dirs

        engine = WorkflowEngine(
            schema_directory=schema_dir,
            prompt_directory=prompt_dir,
            llm_client=mock_llm_client,
        )

        workflow = {
            "workflow_id": "test_constraints",
            "workflow_name": "Test Constraints",
            "version": "1.0.0",
            "execution_strategy": "sequential",
            "inherited_constraints": {
                "domain": "legal",
                "tone": "formal",
                "audience": "lawyers",
                "token_budget": "generous",
                "error_tolerance": "low",
                "other_constraints": [],
            },
            "workflow_input": {"schema": {"source_type": "inline", "inline": {}}},
            "workflow_output": {"schema": {"source_type": "inline", "inline": {}}},
            "nodes": [
                {
                    "node_id": "task1",
                    "node_type": "task",
                    "dependencies": [],
                    "agent_component": {
                        "input_schema": {"source_type": "file", "file_path": "task_input.json"},
                        "output_schema": {"source_type": "file", "file_path": "task_output.json"},
                        "system_prompt": {"source_type": "file", "file_path": "task/system.md"},
                    },
                    "input_mapping": {},
                }
            ],
        }

        workflow_input = {"text": "test"}

        # Initialize execution
        engine._validate_workflow(workflow)
        engine._initialize_execution(workflow, workflow_input)

        # Verify NodeExecutor has constraints
        assert engine._node_executor._inherited_constraints == workflow["inherited_constraints"]

    def test_node_execution_with_constraints_metadata(self, temp_dirs, mock_llm_client):
        """Test that node execution includes constraint metadata."""
        schema_dir, prompt_dir = temp_dirs

        engine = WorkflowEngine(
            schema_directory=schema_dir,
            prompt_directory=prompt_dir,
            llm_client=mock_llm_client,
        )

        workflow = {
            "workflow_id": "test_constraints",
            "workflow_name": "Test Constraints",
            "version": "1.0.0",
            "execution_strategy": "sequential",
            "inherited_constraints": {
                "domain": "financial",
                "tone": "professional",
                "audience": "executives",
                "token_budget": "tight",
                "error_tolerance": "medium",
                "other_constraints": [
                    "max_node_execution_time_seconds: 5",
                ],
            },
            "workflow_input": {"schema": {"source_type": "inline", "inline": {}}},
            "workflow_output": {"schema": {"source_type": "inline", "inline": {}}},
            "nodes": [
                {
                    "node_id": "task1",
                    "node_type": "task",
                    "dependencies": [],
                    "agent_component": {
                        "input_schema": {"source_type": "file", "file_path": "task_input.json"},
                        "output_schema": {"source_type": "file", "file_path": "task_output.json"},
                        "system_prompt": {"source_type": "file", "file_path": "task/system.md"},
                    },
                    "input_mapping": {},
                }
            ],
        }

        workflow_input = {"text": "test"}
        result = engine.execute(workflow, workflow_input)

        assert result.success
        # Verify constraint metadata is in node result
        task1_result = result.node_results.get("task1")
        assert task1_result is not None
        assert task1_result.metadata.get("inherited_constraints_applied") is True
        assert task1_result.metadata.get("max_execution_time_seconds") == 5.0

    def test_no_constraints_workflow_still_works(self, temp_dirs, mock_llm_client):
        """Test that workflows without inherited_constraints still work."""
        schema_dir, prompt_dir = temp_dirs

        engine = WorkflowEngine(
            schema_directory=schema_dir,
            prompt_directory=prompt_dir,
            llm_client=mock_llm_client,
        )

        workflow = {
            "workflow_id": "test_no_constraints",
            "workflow_name": "Test No Constraints",
            "version": "1.0.0",
            "execution_strategy": "sequential",
            "workflow_input": {"schema": {"source_type": "inline", "inline": {}}},
            "workflow_output": {"schema": {"source_type": "inline", "inline": {}}},
            "nodes": [
                {
                    "node_id": "task1",
                    "node_type": "task",
                    "dependencies": [],
                    "agent_component": {
                        "input_schema": {"source_type": "file", "file_path": "task_input.json"},
                        "output_schema": {"source_type": "file", "file_path": "task_output.json"},
                        "system_prompt": {"source_type": "file", "file_path": "task/system.md"},
                    },
                    "input_mapping": {},
                }
            ],
        }

        workflow_input = {"text": "test"}
        result = engine.execute(workflow, workflow_input)

        assert result.success
        # Verify no constraint metadata when constraints not present
        task1_result = result.node_results.get("task1")
        assert task1_result is not None
        assert "inherited_constraints_applied" not in task1_result.metadata

    def test_constraints_cleanup(self, temp_dirs, mock_llm_client):
        """Test that constraints are cleaned up after execution."""
        schema_dir, prompt_dir = temp_dirs

        engine = WorkflowEngine(
            schema_directory=schema_dir,
            prompt_directory=prompt_dir,
            llm_client=mock_llm_client,
        )

        workflow = {
            "workflow_id": "test_cleanup",
            "workflow_name": "Test Cleanup",
            "version": "1.0.0",
            "execution_strategy": "sequential",
            "inherited_constraints": {
                "domain": "technical",
                "tone": "casual",
                "audience": "students",
                "token_budget": "moderate",
                "error_tolerance": "high",
                "other_constraints": [],
            },
            "workflow_input": {"schema": {"source_type": "inline", "inline": {}}},
            "workflow_output": {"schema": {"source_type": "inline", "inline": {}}},
            "nodes": [
                {
                    "node_id": "task1",
                    "node_type": "task",
                    "dependencies": [],
                    "agent_component": {
                        "input_schema": {"source_type": "file", "file_path": "task_input.json"},
                        "output_schema": {"source_type": "file", "file_path": "task_output.json"},
                        "system_prompt": {"source_type": "file", "file_path": "task/system.md"},
                    },
                    "input_mapping": {},
                }
            ],
        }

        workflow_input = {"text": "test"}
        result = engine.execute(workflow, workflow_input)

        assert result.success
        # Verify constraints were cleaned up after execution
        assert engine._inherited_constraints == {}
