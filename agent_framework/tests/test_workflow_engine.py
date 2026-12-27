"""Tests for WorkflowEngine class."""

import json
import logging
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import httpx
import openai
import pytest
from openai import OpenAI

from agent_framework.core.limits import RunLimits
from agent_framework.core.prompt_loader import PromptLoader
from agent_framework.core.schema_loader import SchemaLoader
from agent_framework.core.workflow_engine import WorkflowEngine, WorkflowExecutionResult
from agent_framework.tests.records import plain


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

    @pytest.mark.parametrize(
        "argument, value, message",
        [
            ("schema_loader", 1, "<class 'int'>. Must be SchemaLoader-instance."),
            ("prompt_loader", 1, "<class 'int'>. Must be PromptLoader-instance."),
            ("memory", 1, "<class 'int'>. Must be NodeMemory-instance."),
            ("status_logger", 1, "<class 'int'>. Must be WorkflowStatusLogger-instance."),
            ("escalations", 1, "<class 'int'>. Must be EscalationStore-instance."),
            ("max_parallel", 0, "<class 'int'>. Must be positive int-type."),
            ("max_parallel", None, "<class 'NoneType'>. Must be positive int-type."),
            ("default_timeout_seconds", 1.5, "<class 'float'>. Must be positive int-type."),
            ("timeout_override_seconds", 0, "0. Must be positive int-type."),
            ("default_max_tokens", "5", "'5'. Must be positive int-type."),
            ("model_registry_path", " ", "<class 'str'>. Must be non-empty str-type."),
            ("default_model", 1, "<class 'int'>. Must be non-empty str-type."),
            ("allow_import_hooks", None, "<class 'NoneType'>. Must be bool-type."),
            ("model_endpoints", [], "<class 'list'>. Must be Mapping-type."),
        ],
    )
    @pytest.mark.filterwarnings("ignore:.*pass limits=:DeprecationWarning")
    def test_invalid_argument(self, argument, value, message):
        with pytest.raises(AssertionError) as error:
            WorkflowEngine(llm_client=Mock(spec=OpenAI), **{argument: value})
        assert str(error.value) == f"Invalid {argument}: {message}"

    def test_initialization_defaults(self, temp_dirs):
        """Test initialization with default parameters."""

        schema_dir, prompt_dir = temp_dirs

        engine = WorkflowEngine(
            default_model="gpt-4",
            llm_client=Mock(spec=OpenAI),
            schema_loader=SchemaLoader(schema_dir),
            prompt_loader=PromptLoader(prompt_dir),
        )

        assert engine._max_parallel == 10

        assert engine._default_timeout_seconds == 1800

        assert isinstance(engine._llm_client, OpenAI)

    def test_initialization_custom(self, temp_dirs):
        """Test initialization with custom parameters."""

        schema_dir, prompt_dir = temp_dirs

        mock_llm = Mock(spec=OpenAI)

        engine = WorkflowEngine(
            default_model="gpt-4",
            schema_loader=SchemaLoader(schema_dir),
            prompt_loader=PromptLoader(prompt_dir),
            llm_client=mock_llm,
            max_parallel=5,
            default_timeout_seconds=120,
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
            default_model="gpt-4",
            llm_client=Mock(spec=OpenAI),
            schema_loader=schema_loader,
            prompt_loader=prompt_loader,
        )

        assert engine._schema_loader == schema_loader

        assert engine._prompt_loader == prompt_loader


class TestWorkflowEngineValidation:
    """Test suite for workflow validation."""

    @pytest.fixture
    def engine(self, temp_dirs):
        """Create engine with temp directories."""

        schema_dir, prompt_dir = temp_dirs

        return WorkflowEngine(
            default_model="gpt-4",
            llm_client=Mock(spec=OpenAI),
            schema_loader=SchemaLoader(schema_dir),
            prompt_loader=PromptLoader(prompt_dir),
        )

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
            "nodes": [
                {
                    "node_id": "step_1",
                    "node_type": "task",
                    "agent_component": {},
                    "dependencies": [],
                }
            ],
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

        return WorkflowEngine(
            default_model="gpt-4",
            llm_client=Mock(spec=OpenAI),
            schema_loader=SchemaLoader(schema_dir),
            prompt_loader=PromptLoader(prompt_dir),
        )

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
                {"node_id": "a", "node_type": "task", "agent_component": {}, "dependencies": []},
                {"node_id": "b", "node_type": "task", "agent_component": {}, "dependencies": ["a"]},
                {"node_id": "c", "node_type": "task", "agent_component": {}, "dependencies": ["a"]},
                {
                    "node_id": "d",
                    "node_type": "task",
                    "agent_component": {},
                    "dependencies": ["b", "c"],
                },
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

    def test_get_execution_plan_excludes_contained_nodes(self, engine):
        """Group and loop children are listed under their container, not scheduled."""

        workflow = {
            "workflow_id": "test",
            "workflow_name": "Test",
            "version": "1.0.0",
            "execution_strategy": "dag",
            "workflow_input": {"schema": {"source_type": "inline", "inline": {}}},
            "workflow_output": {"schema": {"source_type": "inline", "inline": {}}},
            "nodes": [
                {
                    "node_id": "start",
                    "node_type": "task",
                    "agent_component": {},
                    "dependencies": [],
                },
                {
                    "node_id": "group",
                    "node_type": "group",
                    "dependencies": ["start"],
                    "group_nodes": ["g1", "g2"],
                },
                {"node_id": "g1", "node_type": "task", "agent_component": {}, "dependencies": []},
                {"node_id": "g2", "node_type": "task", "agent_component": {}, "dependencies": []},
                {
                    "node_id": "loop",
                    "node_type": "loop",
                    "dependencies": [],
                    "loop_config": {
                        "condition_type": "fixed_count",
                        "max_iterations": 2,
                        "loop_body": ["body"],
                    },
                },
                {"node_id": "body", "node_type": "task", "agent_component": {}, "dependencies": []},
                # Depends on a group member: runs once the group is done
                {
                    "node_id": "end",
                    "node_type": "task",
                    "agent_component": {},
                    "dependencies": ["g2", "loop"],
                },
            ],
        }

        plan = engine.get_execution_plan(workflow)

        assert plan["valid"], plan.get("errors")
        assert plan["parallel_groups"] == [["start", "loop"], ["group"], ["end"]]
        assert plan["execution_order"] == ["start", "loop", "group", "end"]
        assert plan["root_nodes"] == ["start", "loop"]
        assert plan["leaf_nodes"] == ["end"]
        assert plan["critical_path"] == ["start", "group", "end"]
        assert plan["contained_nodes"] == {"group": ["g1", "g2"], "loop": ["body"]}
        assert plan["total_nodes"] == 7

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

        client = Mock(spec=OpenAI)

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
            default_model="gpt-4",
            schema_loader=SchemaLoader(schema_dir),
            prompt_loader=PromptLoader(prompt_dir),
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

    @staticmethod
    def _run_single_task(temp_dirs, llm_client):
        """Run a one-node workflow with the given LLM client."""

        schema_dir, prompt_dir = temp_dirs
        engine = WorkflowEngine(
            default_model="gpt-4",
            schema_loader=SchemaLoader(schema_dir),
            prompt_loader=PromptLoader(prompt_dir),
            llm_client=llm_client,
        )
        inline_object = {"source_type": "inline", "inline": {"type": "object"}}
        workflow = {
            "workflow_id": "single_task",
            "workflow_name": "Single Task",
            "version": "1.0.0",
            "nodes": [
                {
                    "node_id": "task_1",
                    "node_type": "task",
                    "dependencies": [],
                    "output_mapping": {"is_workflow_output": True},
                    "agent_component": {
                        "input_schema": inline_object,
                        "output_schema": inline_object,
                        "system_prompt": {"source_type": "inline", "inline": "Process."},
                    },
                }
            ],
        }
        return engine.execute(workflow, {})

    def test_execute_with_duck_typed_client(self, temp_dirs):
        """Any object with a callable chat.completions.create runs a workflow (#111)."""

        requests = []

        def create(**request):
            requests.append(request)
            message = SimpleNamespace(content=json.dumps({"result": "ok"}), tool_calls=None)
            return SimpleNamespace(
                choices=[SimpleNamespace(message=message)],
                usage=SimpleNamespace(total_tokens=1),
            )

        client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))

        result = self._run_single_task(temp_dirs, client)

        assert result.success, result.error
        assert len(requests) == 1

    def test_execute_with_wrapper_client(self, temp_dirs, mock_llm_client):
        """A wrapper delegating to another client is accepted (#111)."""

        class CountingClient:
            def __init__(self, inner):
                self.calls = 0
                self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))
                self._inner = inner

            def _create(self, **request):
                self.calls += 1
                return self._inner.chat.completions.create(**request)

        client = CountingClient(mock_llm_client)

        result = self._run_single_task(temp_dirs, client)

        assert result.success, result.error
        assert client.calls == 1
        assert mock_llm_client.chat.completions.create.call_count == 1

    @pytest.mark.parametrize(
        "llm_client",
        [
            object(),
            SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace())),
            SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create="x"))),
        ],
    )
    def test_invalid_llm_client_raises_type_error(self, temp_dirs, llm_client):
        """A client without a callable chat.completions.create is rejected (#111)."""

        schema_dir, prompt_dir = temp_dirs
        with pytest.raises(TypeError, match="chat.completions.create"):
            WorkflowEngine(
                default_model="gpt-4",
                schema_loader=SchemaLoader(schema_dir),
                prompt_loader=PromptLoader(prompt_dir),
                llm_client=llm_client,
            )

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

        return WorkflowEngine(
            default_model="gpt-4",
            llm_client=Mock(spec=OpenAI),
            schema_loader=SchemaLoader(schema_dir),
            prompt_loader=PromptLoader(prompt_dir),
        )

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

        return WorkflowEngine(
            default_model="gpt-4",
            llm_client=Mock(spec=OpenAI),
            schema_loader=SchemaLoader(schema_dir),
            prompt_loader=PromptLoader(prompt_dir),
        )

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

        mock_client = Mock(spec=OpenAI)

        engine.set_llm_client(mock_client)

        assert engine._llm_client == mock_client

    def test_set_llm_client_rejects_invalid_client(self, engine):
        """set_llm_client applies the same check as __init__ (#111)."""

        with pytest.raises(TypeError, match="Invalid llm_client"):
            engine.set_llm_client(object())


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
        client = Mock(spec=OpenAI)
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
            default_model="gpt-4",
            llm_client=Mock(spec=OpenAI),
            schema_loader=SchemaLoader(schema_dir),
            prompt_loader=PromptLoader(prompt_dir),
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

        # For this run only
        assert (engine._node_limit, engine._max_parallel) == (15, 5)

    def test_global_config_workflow_timeout(self, temp_dirs, mock_llm_client):
        """Test that workflow_timeout in global_config is used."""
        schema_dir, prompt_dir = temp_dirs

        engine = WorkflowEngine(
            default_model="gpt-4",
            schema_loader=SchemaLoader(schema_dir),
            prompt_loader=PromptLoader(prompt_dir),
            llm_client=mock_llm_client,
            default_timeout_seconds=300,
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
            default_model="gpt-4",
            schema_loader=SchemaLoader(schema_dir),
            prompt_loader=PromptLoader(prompt_dir),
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
            default_model="gpt-4",
            schema_loader=SchemaLoader(schema_dir),
            prompt_loader=PromptLoader(prompt_dir),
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
            default_model="gpt-4",
            schema_loader=SchemaLoader(schema_dir),
            prompt_loader=PromptLoader(prompt_dir),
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
            default_model="gpt-4",
            schema_loader=SchemaLoader(schema_dir),
            prompt_loader=PromptLoader(prompt_dir),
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
            default_model="gpt-4",
            schema_loader=SchemaLoader(schema_dir),
            prompt_loader=PromptLoader(prompt_dir),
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
                },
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
                        },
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
        client = Mock(spec=OpenAI)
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
            default_model="gpt-4",
            schema_loader=SchemaLoader(schema_dir),
            prompt_loader=PromptLoader(prompt_dir),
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
            default_model="gpt-4",
            schema_loader=SchemaLoader(schema_dir),
            prompt_loader=PromptLoader(prompt_dir),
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
            default_model="gpt-4",
            schema_loader=SchemaLoader(schema_dir),
            prompt_loader=PromptLoader(prompt_dir),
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
            default_model="gpt-4",
            schema_loader=SchemaLoader(schema_dir),
            prompt_loader=PromptLoader(prompt_dir),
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
            default_model="gpt-4",
            schema_loader=SchemaLoader(schema_dir),
            prompt_loader=PromptLoader(prompt_dir),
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


class TestLifecycleHooks:
    """Test suite for workflow lifecycle hooks."""

    @pytest.fixture
    def temp_dirs(self):
        """Create temporary directories for schemas and prompts."""
        with (
            tempfile.TemporaryDirectory() as schema_dir,
            tempfile.TemporaryDirectory() as prompt_dir,
        ):
            # Create required schema files
            schema_path = Path(schema_dir)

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
                    "hooks": {"type": "object"},
                },
            }
            (schema_path / "workflow_definition_schema.json").write_text(
                json.dumps(workflow_schema)
            )

            (schema_path / "task_input.json").write_text(json.dumps({"type": "object"}))
            (schema_path / "task_output.json").write_text(json.dumps({"type": "object"}))

            # Create required prompt files
            prompt_path = Path(prompt_dir)
            (prompt_path / "task").mkdir(exist_ok=True)
            (prompt_path / "task" / "system.md").write_text("Test system prompt")

            yield schema_dir, prompt_dir

    @staticmethod
    def _make_engine(temp_dirs, **kwargs):
        schema_dir, prompt_dir = temp_dirs
        mock_llm = Mock(spec=OpenAI)
        response = Mock()
        response.choices = [Mock()]
        response.choices[0].message.content = json.dumps({"result": "success"})
        response.usage = Mock()
        response.usage.total_tokens = 100
        mock_llm.chat.completions.create.return_value = response

        return WorkflowEngine(
            default_model="gpt-4",
            schema_loader=SchemaLoader(schema_dir),
            prompt_loader=PromptLoader(prompt_dir),
            llm_client=mock_llm,
            **kwargs,
        )

    @pytest.fixture
    def engine(self, temp_dirs):
        """An engine that imports hooks given as module.function paths."""
        return self._make_engine(temp_dirs, allow_import_hooks=True)

    @pytest.fixture
    def strict_engine(self, temp_dirs):
        """An engine with the default: only registered hooks."""
        return self._make_engine(temp_dirs)

    @staticmethod
    def _hook_workflow(hooks):
        return {
            "workflow_id": "test_workflow",
            "workflow_name": "Test Workflow",
            "version": "1.0.0",
            "execution_strategy": "sequential",
            "hooks": hooks,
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

    def test_registered_hooks_are_called(self, strict_engine):
        from agent_framework.tests import test_hooks

        test_hooks.reset_hook_calls()
        strict_engine.register_hook("start", test_hooks.on_start)
        strict_engine.register_hook("node_start", test_hooks.on_node_start)
        workflow = self._hook_workflow({"on_start": "start", "on_node_start": "node_start"})

        assert strict_engine.validate(workflow) == (True, [])
        assert strict_engine.execute(workflow, {"text": "test"}).success
        assert [name for name, _ in test_hooks.hook_calls] == ["on_start", "on_node_start"]

    def test_registered_name_wins_over_import_path(self, engine):
        from agent_framework.tests import test_hooks

        test_hooks.reset_hook_calls()
        calls = []
        engine.register_hook("agent_framework.tests.test_hooks.on_start", calls.append)
        workflow = self._hook_workflow({"on_start": "agent_framework.tests.test_hooks.on_start"})

        assert engine.execute(workflow, {"text": "test"}).success
        assert len(calls) == 1
        assert test_hooks.hook_calls == []

    def test_import_path_rejected_without_opt_in(self, strict_engine, caplog):
        from agent_framework.tests import test_hooks

        test_hooks.reset_hook_calls()
        workflow = self._hook_workflow(
            {
                "on_start": "agent_framework.tests.test_hooks.on_start",
                "on_node_start": "agent_framework.tests.test_hooks.on_node_start",
            }
        )
        with caplog.at_level(logging.WARNING):
            result = strict_engine.execute(workflow, {"text": "test"})

        assert result.success
        assert test_hooks.hook_calls == []
        messages = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
        for hook_name in ("on_start", "on_node_start"):
            assert any(
                m.startswith(f"Hook '{hook_name}' failed") and "not a registered function" in m
                for m in messages
            )

    def test_validate_reports_unknown_hooks(self, strict_engine, engine):
        workflow = self._hook_workflow(
            {"on_start": "agent_framework.tests.test_hooks.on_start", "on_complete": "missing"}
        )

        is_valid, errors = strict_engine.validate(workflow)
        assert not is_valid
        assert errors == [
            "Hook 'on_start' references unknown function "
            "'agent_framework.tests.test_hooks.on_start' (register it with register_hook)",
            "Hook 'on_complete' references unknown function 'missing' "
            "(register it with register_hook)",
        ]
        # With the opt-in, module.function paths are accepted (not imported)
        is_valid, errors = engine.validate(workflow)
        assert not is_valid
        assert errors == [
            "Hook 'on_complete' references unknown function 'missing' "
            "(register it with register_hook)"
        ]

    def test_on_start_hook(self, engine):
        """Test that on_start hook is called at workflow start."""
        from agent_framework.tests import test_hooks

        test_hooks.reset_hook_calls()

        workflow = {
            "workflow_id": "test_workflow",
            "workflow_name": "Test Workflow",
            "version": "1.0.0",
            "execution_strategy": "sequential",
            "hooks": {
                "on_start": "agent_framework.tests.test_hooks.on_start",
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
        # Verify on_start hook was called
        assert len(test_hooks.hook_calls) > 0
        hook_name, context = test_hooks.hook_calls[0]
        assert hook_name == "on_start"
        assert context["workflow_id"] == "test_workflow"
        assert "workflow_input" in context
        assert "timestamp" in context

    def test_on_complete_hook(self, engine):
        """Test that on_complete hook is called at workflow completion."""
        from agent_framework.tests import test_hooks

        test_hooks.reset_hook_calls()

        workflow = {
            "workflow_id": "test_workflow",
            "workflow_name": "Test Workflow",
            "version": "1.0.0",
            "execution_strategy": "sequential",
            "hooks": {
                "on_complete": "agent_framework.tests.test_hooks.on_complete",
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
        # Verify on_complete hook was called
        on_complete_calls = [call for call in test_hooks.hook_calls if call[0] == "on_complete"]
        assert len(on_complete_calls) == 1
        hook_name, context = on_complete_calls[0]
        assert context["workflow_id"] == "test_workflow"
        assert "result" in context
        assert "execution_time_ms" in context
        assert "timestamp" in context

    def test_on_error_hook(self, engine):
        """Test that on_error hook is called when workflow fails."""
        from agent_framework.tests import test_hooks

        test_hooks.reset_hook_calls()

        workflow = {
            "workflow_id": "test_workflow",
            "workflow_name": "Test Workflow",
            "version": "1.0.0",
            "execution_strategy": "sequential",
            "hooks": {
                "on_error": "agent_framework.tests.test_hooks.on_error",
            },
            "workflow_input": {"schema": {"source_type": "inline", "inline": {}}},
            "workflow_output": {"schema": {"source_type": "inline", "inline": {}}},
            "nodes": [
                {
                    "node_id": "task1",
                    "node_type": "task",
                    "dependencies": [],
                    "agent_component": {
                        "input_schema": {"source_type": "file", "file_path": "nonexistent.json"},
                        "output_schema": {"source_type": "file", "file_path": "task_output.json"},
                        "system_prompt": {"source_type": "file", "file_path": "task/system.md"},
                    },
                    "input_mapping": {},
                }
            ],
        }

        workflow_input = {"text": "test"}
        result = engine.execute(workflow, workflow_input)

        assert not result.success
        # Verify on_error hook was called
        on_error_calls = [call for call in test_hooks.hook_calls if call[0] == "on_error"]
        assert len(on_error_calls) == 1
        hook_name, context = on_error_calls[0]
        assert context["workflow_id"] == "test_workflow"
        assert "error" in context
        assert "error_type" in context
        assert "timestamp" in context

    def test_on_node_start_hook(self, engine):
        """Test that on_node_start hook is called when node starts."""
        from agent_framework.tests import test_hooks

        test_hooks.reset_hook_calls()

        workflow = {
            "workflow_id": "test_workflow",
            "workflow_name": "Test Workflow",
            "version": "1.0.0",
            "execution_strategy": "sequential",
            "hooks": {
                "on_node_start": "agent_framework.tests.test_hooks.on_node_start",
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
        # Verify on_node_start hook was called
        on_node_start_calls = [call for call in test_hooks.hook_calls if call[0] == "on_node_start"]
        assert len(on_node_start_calls) == 1
        hook_name, context = on_node_start_calls[0]
        assert context["node_id"] == "task1"
        assert context["node_type"] == "task"
        assert context["workflow_id"] == "test_workflow"
        assert "timestamp" in context

    def test_on_node_complete_hook(self, engine):
        """Test that on_node_complete hook is called when node completes."""
        from agent_framework.tests import test_hooks

        test_hooks.reset_hook_calls()

        workflow = {
            "workflow_id": "test_workflow",
            "workflow_name": "Test Workflow",
            "version": "1.0.0",
            "execution_strategy": "sequential",
            "hooks": {
                "on_node_complete": "agent_framework.tests.test_hooks.on_node_complete",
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
        # Verify on_node_complete hook was called
        on_node_complete_calls = [
            call for call in test_hooks.hook_calls if call[0] == "on_node_complete"
        ]
        assert len(on_node_complete_calls) == 1
        hook_name, context = on_node_complete_calls[0]
        assert context["node_id"] == "task1"
        assert context["node_type"] == "task"
        assert context["workflow_id"] == "test_workflow"
        assert "output" in context
        assert "execution_time_ms" in context
        assert context["success"] is True
        assert "timestamp" in context

    def test_on_node_error_hook(self, engine):
        """Test that on_node_error hook is called when node fails."""
        from agent_framework.tests import test_hooks

        test_hooks.reset_hook_calls()

        # Mock LLM to raise an error
        engine._llm_client.chat.completions.create.side_effect = RuntimeError("LLM failed")

        workflow = {
            "workflow_id": "test_workflow",
            "workflow_name": "Test Workflow",
            "version": "1.0.0",
            "execution_strategy": "sequential",
            "hooks": {
                "on_node_error": "agent_framework.tests.test_hooks.on_node_error",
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

        assert not result.success
        # Verify on_node_error hook was called
        on_node_error_calls = [call for call in test_hooks.hook_calls if call[0] == "on_node_error"]
        assert len(on_node_error_calls) == 1
        hook_name, context = on_node_error_calls[0]
        assert context["node_id"] == "task1"
        assert context["node_type"] == "task"
        assert context["workflow_id"] == "test_workflow"
        assert "error" in context
        assert "error_type" in context
        assert "timestamp" in context

    def test_all_hooks_together(self, engine):
        """Test that all hooks work together correctly."""
        from agent_framework.tests import test_hooks

        test_hooks.reset_hook_calls()

        workflow = {
            "workflow_id": "test_workflow",
            "workflow_name": "Test Workflow",
            "version": "1.0.0",
            "execution_strategy": "sequential",
            "hooks": {
                "on_start": "agent_framework.tests.test_hooks.on_start",
                "on_node_start": "agent_framework.tests.test_hooks.on_node_start",
                "on_node_complete": "agent_framework.tests.test_hooks.on_node_complete",
                "on_complete": "agent_framework.tests.test_hooks.on_complete",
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
        # Verify all hooks were called in the correct order
        hook_names = [call[0] for call in test_hooks.hook_calls]
        assert hook_names == ["on_start", "on_node_start", "on_node_complete", "on_complete"]

    def test_hooks_with_multiple_nodes(self, engine):
        """Test that node hooks are called for each node."""
        from agent_framework.tests import test_hooks

        test_hooks.reset_hook_calls()

        workflow = {
            "workflow_id": "test_workflow",
            "workflow_name": "Test Workflow",
            "version": "1.0.0",
            "execution_strategy": "sequential",
            "hooks": {
                "on_node_start": "agent_framework.tests.test_hooks.on_node_start",
                "on_node_complete": "agent_framework.tests.test_hooks.on_node_complete",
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
                },
                {
                    "node_id": "task2",
                    "node_type": "task",
                    "dependencies": ["task1"],
                    "agent_component": {
                        "input_schema": {"source_type": "file", "file_path": "task_input.json"},
                        "output_schema": {"source_type": "file", "file_path": "task_output.json"},
                        "system_prompt": {"source_type": "file", "file_path": "task/system.md"},
                    },
                    "input_mapping": {},
                },
            ],
        }

        workflow_input = {"text": "test"}
        result = engine.execute(workflow, workflow_input)

        assert result.success
        # Verify hooks were called for both nodes
        on_node_start_calls = [call for call in test_hooks.hook_calls if call[0] == "on_node_start"]
        on_node_complete_calls = [
            call for call in test_hooks.hook_calls if call[0] == "on_node_complete"
        ]

        assert len(on_node_start_calls) == 2
        assert len(on_node_complete_calls) == 2

        # Verify node IDs
        start_node_ids = [call[1]["node_id"] for call in on_node_start_calls]
        assert "task1" in start_node_ids
        assert "task2" in start_node_ids

    def test_workflow_without_hooks(self, engine):
        """Test that workflows without hooks still work correctly."""
        workflow = {
            "workflow_id": "test_workflow",
            "workflow_name": "Test Workflow",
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

    def test_failing_hook_does_not_break_workflow(self, engine, caplog, capsys):
        """Failing workflow and node hooks are logged as warnings, not printed."""
        from agent_framework.tests import test_hooks

        test_hooks.reset_hook_calls()

        workflow = {
            "workflow_id": "test_workflow",
            "workflow_name": "Test Workflow",
            "version": "1.0.0",
            "execution_strategy": "sequential",
            "hooks": {
                "on_start": "agent_framework.tests.test_hooks.failing_hook",
                "on_node_start": "agent_framework.tests.test_hooks.failing_hook",
                "on_complete": "agent_framework.tests.test_hooks.on_complete",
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
        with caplog.at_level(logging.WARNING):
            result = engine.execute(workflow, workflow_input)

        # Workflow should still succeed despite the failing hooks
        assert result.success

        # Verify that on_complete hook was still called
        on_complete_calls = [call for call in test_hooks.hook_calls if call[0] == "on_complete"]
        assert len(on_complete_calls) == 1

        # Both failures are logged as warnings by the module loggers, not printed
        warnings = {
            (r.name, r.getMessage().split(":")[0])
            for r in caplog.records
            if r.levelno == logging.WARNING
        }
        assert ("agent_framework.core.workflow_engine", "Hook 'on_start' failed") in warnings
        assert ("agent_framework.core.node_executor", "Hook 'on_node_start' failed") in warnings
        assert "Hook" not in capsys.readouterr().out

    def test_hooks_cleanup_after_execution(self, engine):
        """Test that hooks are cleaned up after workflow execution."""
        workflow = {
            "workflow_id": "test_workflow",
            "workflow_name": "Test Workflow",
            "version": "1.0.0",
            "execution_strategy": "sequential",
            "hooks": {
                "on_start": "agent_framework.tests.test_hooks.on_start",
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
        # Verify hooks were cleaned up after execution
        assert engine._hooks == {}


class TestErrorHandlingStrategies:
    """Test suite for error handling strategies."""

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

            # Create task schemas
            task_input_schema = {
                "type": "object",
                "properties": {"text": {"type": "string"}},
            }

            task_output_schema = {
                "type": "object",
                "properties": {"result": {"type": "string"}},
            }

            with open(schema_dir / "task_input.json", "w") as f:
                json.dump(task_input_schema, f)

            with open(schema_dir / "task_output.json", "w") as f:
                json.dump(task_output_schema, f)

            # Create prompt
            prompt_dir_task = prompt_dir / "task"
            prompt_dir_task.mkdir()
            with open(prompt_dir_task / "system.md", "w") as f:
                f.write("Process the text.")

            yield str(schema_dir), str(prompt_dir)

    @pytest.fixture
    def engine(self, temp_dirs):
        """Create a WorkflowEngine instance."""
        schema_dir, prompt_dir = temp_dirs
        mock_llm = Mock(spec=OpenAI)
        response = Mock()
        response.choices = [Mock()]
        response.choices[0].message.content = '{"result": "processed"}'
        response.usage = Mock()
        response.usage.total_tokens = 100
        mock_llm.chat.completions.create.return_value = response
        return WorkflowEngine(
            default_model="gpt-4",
            schema_loader=SchemaLoader(schema_dir),
            prompt_loader=PromptLoader(prompt_dir),
            llm_client=mock_llm,
            allow_import_hooks=True,
        )

    def test_retry_strategy_success_first_attempt(self, engine):
        """Test retry strategy succeeds on first attempt."""
        workflow = {
            "workflow_id": "test_workflow",
            "workflow_name": "Test Workflow",
            "version": "1.0.0",
            "execution_strategy": "sequential",
            "workflow_input": {"schema": {"source_type": "inline", "inline": {}}},
            "workflow_output": {"schema": {"source_type": "inline", "inline": {}}},
            "nodes": [
                {
                    "node_id": "task1",
                    "node_type": "task",
                    "dependencies": [],
                    "error_handling": {
                        "strategy": "retry",
                        "max_retries": 3,
                    },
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
        assert "task1" in result.node_results
        node_result = result.node_results["task1"]
        assert node_result.success
        assert node_result.metadata.get("error_handling_strategy") == "retry"
        assert node_result.metadata.get("max_retries") == 3
        assert node_result.attempts == 1

    def test_retry_strategy_with_failures(self, engine):
        """Test retry strategy retries on failure."""
        # Make the LLM fail twice then succeed
        call_count = [0]

        def mock_create(*args, **kwargs):
            call_count[0] += 1
            if call_count[0] < 3:
                raise Exception("Simulated LLM failure")
            return Mock(choices=[Mock(message=Mock(content='{"result": "processed"}'))])

        engine._llm_client.chat.completions.create = mock_create

        workflow = {
            "workflow_id": "test_workflow",
            "workflow_name": "Test Workflow",
            "version": "1.0.0",
            "execution_strategy": "sequential",
            "workflow_input": {"schema": {"source_type": "inline", "inline": {}}},
            "workflow_output": {"schema": {"source_type": "inline", "inline": {}}},
            "nodes": [
                {
                    "node_id": "task1",
                    "node_type": "task",
                    "dependencies": [],
                    "error_handling": {
                        "strategy": "retry",
                        "max_retries": 3,
                    },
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
        # Should have attempted 3 times (2 failures + 1 success)
        assert call_count[0] == 3

    def test_skip_strategy_success(self, engine):
        """Test skip strategy with successful execution."""
        workflow = {
            "workflow_id": "test_workflow",
            "workflow_name": "Test Workflow",
            "version": "1.0.0",
            "execution_strategy": "sequential",
            "workflow_input": {"schema": {"source_type": "inline", "inline": {}}},
            "workflow_output": {"schema": {"source_type": "inline", "inline": {}}},
            "nodes": [
                {
                    "node_id": "task1",
                    "node_type": "task",
                    "dependencies": [],
                    "error_handling": {
                        "strategy": "skip",
                    },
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
        assert "task1" in result.node_results
        node_result = result.node_results["task1"]
        assert node_result.success
        assert node_result.metadata.get("error_handling_strategy") == "skip"

    def test_skip_strategy_with_error(self, engine):
        """Test skip strategy skips errors and continues."""
        # Make the LLM always fail
        engine._llm_client.chat.completions.create.side_effect = Exception("Simulated LLM failure")

        workflow = {
            "workflow_id": "test_workflow",
            "workflow_name": "Test Workflow",
            "version": "1.0.0",
            "execution_strategy": "sequential",
            "workflow_input": {"schema": {"source_type": "inline", "inline": {}}},
            "workflow_output": {"schema": {"source_type": "inline", "inline": {}}},
            "nodes": [
                {
                    "node_id": "task1",
                    "node_type": "task",
                    "dependencies": [],
                    "error_handling": {
                        "strategy": "skip",
                    },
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

        # Workflow should succeed despite node failure
        assert result.success
        assert "task1" in result.node_results
        node_result = result.node_results["task1"]
        # Node should be marked as success (skipped)
        assert node_result.success
        assert node_result.metadata.get("error_handling_strategy") == "skip"
        assert "skipped_due_to_error" in node_result.metadata

    def test_fallback_strategy_success(self, engine):
        """Test fallback strategy with successful primary execution."""
        workflow = {
            "workflow_id": "test_workflow",
            "workflow_name": "Test Workflow",
            "version": "1.0.0",
            "execution_strategy": "sequential",
            "workflow_input": {"schema": {"source_type": "inline", "inline": {}}},
            "workflow_output": {"schema": {"source_type": "inline", "inline": {}}},
            "nodes": [
                {
                    "node_id": "task1",
                    "node_type": "task",
                    "dependencies": [],
                    "error_handling": {
                        "strategy": "fallback",
                        "fallback_node": "task2",
                    },
                    "agent_component": {
                        "input_schema": {"source_type": "file", "file_path": "task_input.json"},
                        "output_schema": {"source_type": "file", "file_path": "task_output.json"},
                        "system_prompt": {"source_type": "file", "file_path": "task/system.md"},
                    },
                    "input_mapping": {},
                },
                {
                    "node_id": "task2",
                    "node_type": "task",
                    "dependencies": [],
                    "agent_component": {
                        "input_schema": {"source_type": "file", "file_path": "task_input.json"},
                        "output_schema": {"source_type": "file", "file_path": "task_output.json"},
                        "system_prompt": {"source_type": "file", "file_path": "task/system.md"},
                    },
                    "input_mapping": {},
                },
            ],
        }

        workflow_input = {"text": "test"}
        result = engine.execute(workflow, workflow_input)

        assert result.success
        assert "task1" in result.node_results
        node_result = result.node_results["task1"]
        assert node_result.success
        assert node_result.metadata.get("error_handling_strategy") == "fallback"
        assert node_result.metadata.get("fallback_used") is False

    def test_fallback_strategy_uses_fallback(self, engine):
        """Test fallback strategy uses fallback node on failure."""
        # Make first task fail, second succeed
        call_count = [0]

        def mock_create(*args, **kwargs):
            call_count[0] += 1
            if call_count[0] == 1:
                raise Exception("Simulated LLM failure")
            return Mock(choices=[Mock(message=Mock(content='{"result": "fallback result"}'))])

        engine._llm_client.chat.completions.create = mock_create

        workflow = {
            "workflow_id": "test_workflow",
            "workflow_name": "Test Workflow",
            "version": "1.0.0",
            "execution_strategy": "sequential",
            "workflow_input": {"schema": {"source_type": "inline", "inline": {}}},
            "workflow_output": {"schema": {"source_type": "inline", "inline": {}}},
            "nodes": [
                {
                    "node_id": "task1",
                    "node_type": "task",
                    "dependencies": [],
                    "error_handling": {
                        "strategy": "fallback",
                        "fallback_node": "task2",
                        "max_retries": 0,  # use the fallback on the first failure
                    },
                    "agent_component": {
                        "input_schema": {"source_type": "file", "file_path": "task_input.json"},
                        "output_schema": {"source_type": "file", "file_path": "task_output.json"},
                        "system_prompt": {"source_type": "file", "file_path": "task/system.md"},
                    },
                    "input_mapping": {},
                },
                {
                    "node_id": "task2",
                    "node_type": "task",
                    "dependencies": [],
                    "agent_component": {
                        "input_schema": {"source_type": "file", "file_path": "task_input.json"},
                        "output_schema": {"source_type": "file", "file_path": "task_output.json"},
                        "system_prompt": {"source_type": "file", "file_path": "task/system.md"},
                    },
                    "input_mapping": {},
                },
            ],
        }

        workflow_input = {"text": "test"}
        result = engine.execute(workflow, workflow_input)

        assert result.success
        assert "task1" in result.node_results
        node_result = result.node_results["task1"]
        assert node_result.success
        assert node_result.metadata.get("error_handling_strategy") == "fallback"
        assert node_result.metadata.get("fallback_used") is True
        assert node_result.metadata.get("fallback_node") == "task2"

    def test_escalate_strategy_success(self, engine):
        """Test escalate strategy with successful execution."""
        workflow = {
            "workflow_id": "test_workflow",
            "workflow_name": "Test Workflow",
            "version": "1.0.0",
            "execution_strategy": "sequential",
            "workflow_input": {"schema": {"source_type": "inline", "inline": {}}},
            "workflow_output": {"schema": {"source_type": "inline", "inline": {}}},
            "nodes": [
                {
                    "node_id": "task1",
                    "node_type": "task",
                    "dependencies": [],
                    "error_handling": {
                        "strategy": "escalate",
                        "escalation_handler": "agent_framework.tests.test_hooks.on_error",
                    },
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
        assert "task1" in result.node_results
        node_result = result.node_results["task1"]
        assert node_result.success
        assert node_result.metadata.get("error_handling_strategy") == "escalate"

    def test_escalate_strategy_calls_handler(self, engine):
        """Test escalate strategy calls escalation handler on failure."""
        # Make the LLM fail
        engine._llm_client.chat.completions.create.side_effect = Exception("Simulated LLM failure")

        workflow = {
            "workflow_id": "test_workflow",
            "workflow_name": "Test Workflow",
            "version": "1.0.0",
            "execution_strategy": "sequential",
            "workflow_input": {"schema": {"source_type": "inline", "inline": {}}},
            "workflow_output": {"schema": {"source_type": "inline", "inline": {}}},
            "nodes": [
                {
                    "node_id": "task1",
                    "node_type": "task",
                    "dependencies": [],
                    "error_handling": {
                        "strategy": "escalate",
                        "escalation_handler": "agent_framework.tests.test_hooks.on_error",
                    },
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

        # Workflow should fail (escalate doesn't prevent failure)
        assert not result.success

    def test_global_error_handling_override(self, engine):
        """Test that node-level error handling overrides global config."""
        workflow = {
            "workflow_id": "test_workflow",
            "workflow_name": "Test Workflow",
            "version": "1.0.0",
            "execution_strategy": "sequential",
            "global_config": {
                "default_error_handling": {
                    "strategy": "retry",
                    "max_retries": 5,
                },
            },
            "workflow_input": {"schema": {"source_type": "inline", "inline": {}}},
            "workflow_output": {"schema": {"source_type": "inline", "inline": {}}},
            "nodes": [
                {
                    "node_id": "task1",
                    "node_type": "task",
                    "dependencies": [],
                    "error_handling": {
                        "strategy": "skip",  # Override global
                    },
                    "agent_component": {
                        "input_schema": {"source_type": "file", "file_path": "task_input.json"},
                        "output_schema": {"source_type": "file", "file_path": "task_output.json"},
                        "system_prompt": {"source_type": "file", "file_path": "task/system.md"},
                    },
                    "input_mapping": {},
                }
            ],
        }

        # Make the LLM fail
        engine._llm_client.chat.completions.create.side_effect = Exception("Simulated LLM failure")

        workflow_input = {"text": "test"}
        result = engine.execute(workflow, workflow_input)

        # Should succeed because skip strategy was used instead of retry
        assert result.success
        node_result = result.node_results["task1"]
        assert node_result.metadata.get("error_handling_strategy") == "skip"


class TestOrchestrationHints:
    """Test suite for orchestration hints feature."""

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

            # Create task schema files
            task_input_schema = {"type": "object", "properties": {"text": {"type": "string"}}}
            task_output_schema = {"type": "object", "properties": {"result": {"type": "string"}}}

            with open(schema_dir / "task_input.json", "w") as f:
                json.dump(task_input_schema, f)

            with open(schema_dir / "task_output.json", "w") as f:
                json.dump(task_output_schema, f)

            # Create prompt file
            task_prompt_dir = prompt_dir / "task"
            task_prompt_dir.mkdir(parents=True, exist_ok=True)
            with open(task_prompt_dir / "system.md", "w") as f:
                f.write("Process the input text.")

            yield str(schema_dir), str(prompt_dir)

    @pytest.fixture
    def mock_llm_client(self):
        """Create a mock LLM client."""
        mock = Mock(spec=OpenAI)
        mock.chat.completions.create.return_value = Mock(
            choices=[Mock(message=Mock(content='{"result": "success"}'))]
        )
        return mock

    @pytest.fixture
    def engine(self, temp_dirs, mock_llm_client):
        """Create a WorkflowEngine instance."""
        schema_dir, prompt_dir = temp_dirs
        engine = WorkflowEngine(
            default_model="gpt-4",
            schema_loader=SchemaLoader(schema_dir),
            prompt_loader=PromptLoader(prompt_dir),
            llm_client=mock_llm_client,
        )
        return engine

    def test_can_fail_gracefully_false_stops_execution(self, engine):
        """Test that nodes with can_fail_gracefully=false stop execution on failure."""
        workflow = {
            "workflow_id": "test_workflow",
            "workflow_name": "Test Workflow",
            "version": "1.0",
            "execution_strategy": "sequential",
            "workflow_input": {
                "schema": {
                    "source_type": "inline",
                    "inline": {"type": "object", "properties": {"text": {"type": "string"}}},
                },
            },
            "workflow_output": {
                "schema": {"source_type": "inline", "inline": {"type": "object"}},
                "output_mapping": {},
            },
            "nodes": [
                {
                    "node_id": "task1",
                    "node_type": "task",
                    "dependencies": [],
                    "orchestration_hints": {
                        "can_fail_gracefully": False,
                        "critical_for_success": True,
                    },
                    "agent_component": {
                        "input_schema": {"source_type": "file", "file_path": "task_input.json"},
                        "output_schema": {"source_type": "file", "file_path": "task_output.json"},
                        "system_prompt": {"source_type": "file", "file_path": "task/system.md"},
                    },
                    "input_mapping": {},
                },
                {
                    "node_id": "task2",
                    "node_type": "task",
                    "dependencies": ["task1"],
                    "orchestration_hints": {
                        "can_fail_gracefully": True,
                    },
                    "agent_component": {
                        "input_schema": {"source_type": "file", "file_path": "task_input.json"},
                        "output_schema": {"source_type": "file", "file_path": "task_output.json"},
                        "system_prompt": {"source_type": "file", "file_path": "task/system.md"},
                    },
                    "input_mapping": {},
                },
            ],
        }

        # Make task1 fail
        engine._llm_client.chat.completions.create.side_effect = Exception("Simulated failure")

        workflow_input = {"text": "test"}
        result = engine.execute(workflow, workflow_input)

        # Execution should fail and task2 should not run
        assert not result.success
        assert "task1" in result.node_results
        assert "task2" not in result.node_results

        # Check metadata
        task1_result = result.node_results["task1"]
        assert task1_result.metadata.get("can_fail_gracefully") is False

    def test_can_fail_gracefully_true_continues_execution(self, engine):
        """Test that nodes with can_fail_gracefully=true continue execution on failure."""
        workflow = {
            "workflow_id": "test_workflow",
            "workflow_name": "Test Workflow",
            "version": "1.0",
            "execution_strategy": "sequential",
            "workflow_input": {
                "schema": {
                    "source_type": "inline",
                    "inline": {"type": "object", "properties": {"text": {"type": "string"}}},
                },
            },
            "workflow_output": {
                "schema": {"source_type": "inline", "inline": {"type": "object"}},
                "output_mapping": {},
            },
            "nodes": [
                {
                    "node_id": "task1",
                    "node_type": "task",
                    "dependencies": [],
                    "orchestration_hints": {
                        "can_fail_gracefully": True,
                        "critical_for_success": False,
                    },
                    "agent_component": {
                        "input_schema": {"source_type": "file", "file_path": "task_input.json"},
                        "output_schema": {"source_type": "file", "file_path": "task_output.json"},
                        "system_prompt": {"source_type": "file", "file_path": "task/system.md"},
                    },
                    "input_mapping": {},
                },
                {
                    "node_id": "task2",
                    "node_type": "task",
                    "dependencies": [],
                    "orchestration_hints": {
                        "can_fail_gracefully": True,
                    },
                    "agent_component": {
                        "input_schema": {"source_type": "file", "file_path": "task_input.json"},
                        "output_schema": {"source_type": "file", "file_path": "task_output.json"},
                        "system_prompt": {"source_type": "file", "file_path": "task/system.md"},
                    },
                    "input_mapping": {},
                },
            ],
        }

        # Make task1 fail but task2 succeed
        call_count = 0

        def side_effect(*args, **kwargs):
            nonlocal call_count
            call_count += 1
            # task1 uses the default retry strategy (3 attempts): fail all of them
            if call_count <= 3:
                raise Exception("Simulated failure in task1")
            return Mock(choices=[Mock(message=Mock(content='{"result": "success"}'))])

        engine._llm_client.chat.completions.create.side_effect = side_effect

        workflow_input = {"text": "test"}
        result = engine.execute(workflow, workflow_input)

        # Execution should continue and complete successfully
        assert result.success
        assert "task1" in result.node_results
        assert "task2" in result.node_results

        # Check that task1 failed but task2 succeeded
        task1_result = result.node_results["task1"]
        assert not task1_result.success
        assert task1_result.metadata.get("can_fail_gracefully") is True

        task2_result = result.node_results["task2"]
        assert task2_result.success

    def test_critical_for_success_overrides_can_fail_gracefully(self, engine, monkeypatch):
        """A failed critical_for_success node fails the workflow even if it may fail
        gracefully."""
        # The validator rejects both hints; bypass it to check the engine's own rule
        monkeypatch.setattr(engine._validator, "validate_orchestration_hints", lambda _: (True, []))
        task = {
            "node_type": "task",
            "agent_component": {
                "input_schema": {"source_type": "file", "file_path": "task_input.json"},
                "output_schema": {"source_type": "file", "file_path": "task_output.json"},
                "system_prompt": {"source_type": "file", "file_path": "task/system.md"},
            },
            "input_mapping": {},
        }
        workflow = {
            "workflow_id": "test_workflow",
            "workflow_name": "Test Workflow",
            "version": "1.0",
            "execution_strategy": "sequential",
            "workflow_input": {
                "schema": {"source_type": "inline", "inline": {"type": "object"}},
            },
            "workflow_output": {
                "schema": {"source_type": "inline", "inline": {"type": "object"}},
                "output_mapping": {},
            },
            "nodes": [
                {
                    **task,
                    "node_id": "task1",
                    "dependencies": [],
                    "orchestration_hints": {
                        "can_fail_gracefully": True,
                        "critical_for_success": True,
                    },
                },
                {**task, "node_id": "task2", "dependencies": []},
            ],
        }
        engine._llm_client.chat.completions.create.side_effect = Exception("Simulated failure")

        result = engine.execute(workflow, {"text": "test"})

        assert not result.success
        assert "Node 'task1' failed" in result.error
        assert "task2" not in result.node_results
        assert result.node_results["task1"].metadata.get("can_fail_gracefully") is False

    def test_parallel_candidate_optimization(self, engine):
        """Test that parallel_candidate hint optimizes execution order."""
        workflow = {
            "workflow_id": "test_workflow",
            "workflow_name": "Test Workflow",
            "version": "1.0",
            "execution_strategy": "parallel",
            "workflow_input": {
                "schema": {
                    "source_type": "inline",
                    "inline": {"type": "object", "properties": {"text": {"type": "string"}}},
                },
            },
            "workflow_output": {
                "schema": {"source_type": "inline", "inline": {"type": "object"}},
                "output_mapping": {},
            },
            "nodes": [
                {
                    "node_id": "task1",
                    "node_type": "task",
                    "dependencies": [],
                    "orchestration_hints": {
                        "parallel_candidate": True,
                    },
                    "agent_component": {
                        "input_schema": {"source_type": "file", "file_path": "task_input.json"},
                        "output_schema": {"source_type": "file", "file_path": "task_output.json"},
                        "system_prompt": {"source_type": "file", "file_path": "task/system.md"},
                    },
                    "input_mapping": {},
                },
                {
                    "node_id": "task2",
                    "node_type": "task",
                    "dependencies": [],
                    "orchestration_hints": {
                        "parallel_candidate": False,
                    },
                    "agent_component": {
                        "input_schema": {"source_type": "file", "file_path": "task_input.json"},
                        "output_schema": {"source_type": "file", "file_path": "task_output.json"},
                        "system_prompt": {"source_type": "file", "file_path": "task/system.md"},
                    },
                    "input_mapping": {},
                },
                {
                    "node_id": "task3",
                    "node_type": "task",
                    "dependencies": [],
                    "orchestration_hints": {
                        "parallel_candidate": True,
                    },
                    "agent_component": {
                        "input_schema": {"source_type": "file", "file_path": "task_input.json"},
                        "output_schema": {"source_type": "file", "file_path": "task_output.json"},
                        "system_prompt": {"source_type": "file", "file_path": "task/system.md"},
                    },
                    "input_mapping": {},
                },
            ],
        }

        workflow_input = {"text": "test"}
        result = engine.execute(workflow, workflow_input)

        # All tasks should complete successfully
        assert result.success
        assert len(result.node_results) == 3

    def test_orchestration_hints_with_dag_strategy(self, engine):
        """Test orchestration hints work with DAG execution strategy."""
        workflow = {
            "workflow_id": "test_workflow",
            "workflow_name": "Test Workflow",
            "version": "1.0",
            "execution_strategy": "dag",
            "workflow_input": {
                "schema": {
                    "source_type": "inline",
                    "inline": {"type": "object", "properties": {"text": {"type": "string"}}},
                },
            },
            "workflow_output": {
                "schema": {"source_type": "inline", "inline": {"type": "object"}},
                "output_mapping": {},
            },
            "nodes": [
                {
                    "node_id": "task1",
                    "node_type": "task",
                    "dependencies": [],
                    "orchestration_hints": {
                        "can_fail_gracefully": True,
                        "parallel_candidate": True,
                    },
                    "agent_component": {
                        "input_schema": {"source_type": "file", "file_path": "task_input.json"},
                        "output_schema": {"source_type": "file", "file_path": "task_output.json"},
                        "system_prompt": {"source_type": "file", "file_path": "task/system.md"},
                    },
                    "input_mapping": {},
                },
                {
                    "node_id": "task2",
                    "node_type": "task",
                    "dependencies": ["task1"],
                    "orchestration_hints": {
                        "can_fail_gracefully": False,
                        "parallel_candidate": False,
                    },
                    "agent_component": {
                        "input_schema": {"source_type": "file", "file_path": "task_input.json"},
                        "output_schema": {"source_type": "file", "file_path": "task_output.json"},
                        "system_prompt": {"source_type": "file", "file_path": "task/system.md"},
                    },
                    "input_mapping": {},
                },
            ],
        }

        workflow_input = {"text": "test"}
        result = engine.execute(workflow, workflow_input)

        # Execution should complete successfully
        assert result.success
        assert len(result.node_results) == 2


class TestExecutionStrategies:
    """Test suite for different execution strategies and edge cases."""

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
        client = Mock(spec=OpenAI)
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
            default_model="gpt-4",
            schema_loader=SchemaLoader(schema_dir),
            prompt_loader=PromptLoader(prompt_dir),
            llm_client=mock_llm_client,
        )

    def test_parallel_execution_strategy(self, engine):
        """Test parallel execution strategy with independent nodes."""
        workflow = {
            "workflow_id": "parallel_workflow",
            "workflow_name": "Parallel Workflow",
            "version": "1.0",
            "execution_strategy": "parallel",
            "workflow_input": {
                "schema": {
                    "source_type": "inline",
                    "inline": {"type": "object", "properties": {"text": {"type": "string"}}},
                },
            },
            "workflow_output": {
                "schema": {"source_type": "inline", "inline": {"type": "object"}},
                "output_mapping": {
                    "result1": "task1.result",
                    "result2": "task2.result",
                    "result3": "task3.result",
                },
            },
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
                },
                {
                    "node_id": "task2",
                    "node_type": "task",
                    "dependencies": [],
                    "agent_component": {
                        "input_schema": {"source_type": "file", "file_path": "task_input.json"},
                        "output_schema": {"source_type": "file", "file_path": "task_output.json"},
                        "system_prompt": {"source_type": "file", "file_path": "task/system.md"},
                    },
                    "input_mapping": {},
                },
                {
                    "node_id": "task3",
                    "node_type": "task",
                    "dependencies": [],
                    "agent_component": {
                        "input_schema": {"source_type": "file", "file_path": "task_input.json"},
                        "output_schema": {"source_type": "file", "file_path": "task_output.json"},
                        "system_prompt": {"source_type": "file", "file_path": "task/system.md"},
                    },
                    "input_mapping": {},
                },
            ],
        }

        workflow_input = {"text": "test"}
        result = engine.execute(workflow, workflow_input)

        # All three tasks should execute in parallel
        assert result.success
        assert result.nodes_executed == 3
        assert result.nodes_failed == 0
        assert len(result.node_results) == 3

    def test_parallel_execution_with_dependencies(self, engine):
        """Test parallel execution respects dependencies."""
        workflow = {
            "workflow_id": "parallel_dep_workflow",
            "workflow_name": "Parallel with Dependencies",
            "version": "1.0",
            "execution_strategy": "parallel",
            "workflow_input": {
                "schema": {
                    "source_type": "inline",
                    "inline": {"type": "object", "properties": {"text": {"type": "string"}}},
                },
            },
            "workflow_output": {
                "schema": {"source_type": "inline", "inline": {"type": "object"}},
                "output_mapping": {},
            },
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
                },
                {
                    "node_id": "task2",
                    "node_type": "task",
                    "dependencies": ["task1"],
                    "agent_component": {
                        "input_schema": {"source_type": "file", "file_path": "task_input.json"},
                        "output_schema": {"source_type": "file", "file_path": "task_output.json"},
                        "system_prompt": {"source_type": "file", "file_path": "task/system.md"},
                    },
                    "input_mapping": {},
                },
                {
                    "node_id": "task3",
                    "node_type": "task",
                    "dependencies": ["task1"],
                    "agent_component": {
                        "input_schema": {"source_type": "file", "file_path": "task_input.json"},
                        "output_schema": {"source_type": "file", "file_path": "task_output.json"},
                        "system_prompt": {"source_type": "file", "file_path": "task/system.md"},
                    },
                    "input_mapping": {},
                },
            ],
        }

        workflow_input = {"text": "test"}
        result = engine.execute(workflow, workflow_input)

        # task1 executes first, then task2 and task3 execute in parallel
        assert result.success
        assert result.nodes_executed == 3
        assert len(result.node_results) == 3

    def test_dag_execution_strategy(self, engine):
        """Test DAG execution strategy."""
        workflow = {
            "workflow_id": "dag_workflow",
            "workflow_name": "DAG Workflow",
            "version": "1.0",
            "execution_strategy": "dag",
            "workflow_input": {
                "schema": {
                    "source_type": "inline",
                    "inline": {"type": "object", "properties": {"text": {"type": "string"}}},
                },
            },
            "workflow_output": {
                "schema": {"source_type": "inline", "inline": {"type": "object"}},
                "output_mapping": {},
            },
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
                },
                {
                    "node_id": "task2",
                    "node_type": "task",
                    "dependencies": ["task1"],
                    "agent_component": {
                        "input_schema": {"source_type": "file", "file_path": "task_input.json"},
                        "output_schema": {"source_type": "file", "file_path": "task_output.json"},
                        "system_prompt": {"source_type": "file", "file_path": "task/system.md"},
                    },
                    "input_mapping": {},
                },
            ],
        }

        workflow_input = {"text": "test"}
        result = engine.execute(workflow, workflow_input)

        assert result.success
        assert result.nodes_executed == 2
        assert len(result.node_results) == 2

    def test_single_task_execution_strategy(self, engine):
        """Test single_task execution strategy."""
        workflow = {
            "workflow_id": "single_task_workflow",
            "workflow_name": "Single Task Workflow",
            "version": "1.0",
            "execution_strategy": "single_task",
            "workflow_input": {
                "schema": {
                    "source_type": "inline",
                    "inline": {"type": "object", "properties": {"text": {"type": "string"}}},
                },
            },
            "workflow_output": {
                "schema": {"source_type": "inline", "inline": {"type": "object"}},
                "output_mapping": {"result": "task1.result"},
            },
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
                },
            ],
        }

        workflow_input = {"text": "test"}
        result = engine.execute(workflow, workflow_input)

        assert result.success
        assert result.nodes_executed == 1
        assert len(result.node_results) == 1

    def test_single_task_with_empty_nodes(self, engine):
        """Test single_task execution with no nodes."""
        workflow = {
            "workflow_id": "empty_workflow",
            "workflow_name": "Empty Workflow",
            "version": "1.0",
            "execution_strategy": "single_task",
            "workflow_input": {
                "schema": {
                    "source_type": "inline",
                    "inline": {"type": "object", "properties": {"text": {"type": "string"}}},
                },
            },
            "workflow_output": {
                "schema": {"source_type": "inline", "inline": {"type": "object"}},
                "output_mapping": {},
            },
            "nodes": [],
        }

        workflow_input = {"text": "test"}
        result = engine.execute(workflow, workflow_input)

        assert result.success
        assert result.nodes_executed == 0
        assert len(result.node_results) == 0

    def test_unknown_execution_strategy_defaults_to_dag(self, engine):
        """Test that unknown execution strategy defaults to DAG."""
        workflow = {
            "workflow_id": "unknown_strategy_workflow",
            "workflow_name": "Unknown Strategy",
            "version": "1.0",
            "execution_strategy": "unknown_strategy",
            "workflow_input": {
                "schema": {
                    "source_type": "inline",
                    "inline": {"type": "object", "properties": {"text": {"type": "string"}}},
                },
            },
            "workflow_output": {
                "schema": {"source_type": "inline", "inline": {"type": "object"}},
                "output_mapping": {},
            },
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
                },
            ],
        }

        workflow_input = {"text": "test"}
        result = engine.execute(workflow, workflow_input)

        # Should execute successfully using DAG as default
        assert result.success
        assert result.nodes_executed == 1

    def test_timeout_in_sequential_execution(self, engine):
        """Test timeout handling in sequential execution."""
        workflow = {
            "workflow_id": "timeout_workflow",
            "workflow_name": "Timeout Workflow",
            "version": "1.0",
            "execution_strategy": "sequential",
            "workflow_input": {
                "schema": {
                    "source_type": "inline",
                    "inline": {"type": "object", "properties": {"text": {"type": "string"}}},
                },
            },
            "workflow_output": {
                "schema": {"source_type": "inline", "inline": {"type": "object"}},
                "output_mapping": {},
            },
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
                },
            ],
        }

        workflow_input = {"text": "test"}
        # Set very short timeout
        result = engine.execute(workflow, workflow_input, timeout_seconds=0.001)

        # Should timeout
        assert not result.success
        assert "timed out" in result.error.lower() or "timeout" in result.error.lower()

    def test_timeout_in_parallel_execution(self, engine):
        """Test timeout handling in parallel execution."""
        workflow = {
            "workflow_id": "parallel_timeout_workflow",
            "workflow_name": "Parallel Timeout Workflow",
            "version": "1.0",
            "execution_strategy": "parallel",
            "workflow_input": {
                "schema": {
                    "source_type": "inline",
                    "inline": {"type": "object", "properties": {"text": {"type": "string"}}},
                },
            },
            "workflow_output": {
                "schema": {"source_type": "inline", "inline": {"type": "object"}},
                "output_mapping": {},
            },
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
                },
            ],
        }

        workflow_input = {"text": "test"}
        # Set very short timeout
        result = engine.execute(workflow, workflow_input, timeout_seconds=0.001)

        # Should timeout
        assert not result.success
        assert "timed out" in result.error.lower() or "timeout" in result.error.lower()

    def test_parallel_execution_with_node_failure(self, engine, mock_llm_client):
        """Test parallel execution handles node failures gracefully."""

        # Make the mock fail for specific nodes
        def side_effect(*args, **kwargs):
            # Simulate failure
            raise Exception("Node execution failed")

        mock_llm_client.chat.completions.create.side_effect = side_effect

        workflow = {
            "workflow_id": "parallel_failure_workflow",
            "workflow_name": "Parallel Failure Workflow",
            "version": "1.0",
            "execution_strategy": "parallel",
            "workflow_input": {
                "schema": {
                    "source_type": "inline",
                    "inline": {"type": "object", "properties": {"text": {"type": "string"}}},
                },
            },
            "workflow_output": {
                "schema": {"source_type": "inline", "inline": {"type": "object"}},
                "output_mapping": {},
            },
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
                },
                {
                    "node_id": "task2",
                    "node_type": "task",
                    "dependencies": [],
                    "agent_component": {
                        "input_schema": {"source_type": "file", "file_path": "task_input.json"},
                        "output_schema": {"source_type": "file", "file_path": "task_output.json"},
                        "system_prompt": {"source_type": "file", "file_path": "task/system.md"},
                    },
                    "input_mapping": {},
                },
            ],
        }

        workflow_input = {"text": "test"}
        result = engine.execute(workflow, workflow_input)

        # Both nodes should fail but execution completes
        assert len(result.node_results) == 2
        assert result.nodes_failed == 2

    def test_orchestration_hints_optimization_in_parallel(self, engine):
        """Test orchestration hints optimize parallel execution order."""
        workflow = {
            "workflow_id": "parallel_optimization_workflow",
            "workflow_name": "Parallel Optimization",
            "version": "1.0",
            "execution_strategy": "parallel",
            "workflow_input": {
                "schema": {
                    "source_type": "inline",
                    "inline": {"type": "object", "properties": {"text": {"type": "string"}}},
                },
            },
            "workflow_output": {
                "schema": {"source_type": "inline", "inline": {"type": "object"}},
                "output_mapping": {},
            },
            "nodes": [
                {
                    "node_id": "task1",
                    "node_type": "task",
                    "dependencies": [],
                    "orchestration_hints": {
                        "parallel_candidate": False,
                    },
                    "agent_component": {
                        "input_schema": {"source_type": "file", "file_path": "task_input.json"},
                        "output_schema": {"source_type": "file", "file_path": "task_output.json"},
                        "system_prompt": {"source_type": "file", "file_path": "task/system.md"},
                    },
                    "input_mapping": {},
                },
                {
                    "node_id": "task2",
                    "node_type": "task",
                    "dependencies": [],
                    "orchestration_hints": {
                        "parallel_candidate": True,
                    },
                    "agent_component": {
                        "input_schema": {"source_type": "file", "file_path": "task_input.json"},
                        "output_schema": {"source_type": "file", "file_path": "task_output.json"},
                        "system_prompt": {"source_type": "file", "file_path": "task/system.md"},
                    },
                    "input_mapping": {},
                },
            ],
        }

        workflow_input = {"text": "test"}
        result = engine.execute(workflow, workflow_input)

        # Should execute successfully, with parallel candidates prioritized
        assert result.success
        assert result.nodes_executed == 2

    def test_group_node_sequential_execution(self, engine):
        """Test group node with sequential execution."""
        workflow = {
            "workflow_id": "group_sequential_workflow",
            "workflow_name": "Group Sequential Workflow",
            "version": "1.0",
            "execution_strategy": "sequential",
            "workflow_input": {
                "schema": {
                    "source_type": "inline",
                    "inline": {"type": "object", "properties": {"text": {"type": "string"}}},
                },
            },
            "workflow_output": {
                "schema": {"source_type": "inline", "inline": {"type": "object"}},
                "output_mapping": {},
            },
            "nodes": [
                {
                    "node_id": "group1",
                    "node_type": "group",
                    "dependencies": [],
                    "group_nodes": ["task1", "task2"],
                    "group_execution": "sequential",
                },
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
                },
                {
                    "node_id": "task2",
                    "node_type": "task",
                    "dependencies": [],
                    "agent_component": {
                        "input_schema": {"source_type": "file", "file_path": "task_input.json"},
                        "output_schema": {"source_type": "file", "file_path": "task_output.json"},
                        "system_prompt": {"source_type": "file", "file_path": "task/system.md"},
                    },
                    "input_mapping": {},
                },
            ],
        }

        workflow_input = {"text": "test"}
        result = engine.execute(workflow, workflow_input)

        # Group should execute both tasks sequentially
        assert result.success
        # Grouped tasks run only through the group, not as top-level nodes
        assert len(result.node_results) == 1
        group_result = result.node_results["group1"]
        assert group_result.success
        assert group_result.metadata.get("sub_node_count") == 2
        assert set(group_result.output) == {"task1", "task2"}

    def test_group_node_parallel_execution(self, engine):
        """Test group node with parallel execution."""
        workflow = {
            "workflow_id": "group_parallel_workflow",
            "workflow_name": "Group Parallel Workflow",
            "version": "1.0",
            "execution_strategy": "sequential",
            "workflow_input": {
                "schema": {
                    "source_type": "inline",
                    "inline": {"type": "object", "properties": {"text": {"type": "string"}}},
                },
            },
            "workflow_output": {
                "schema": {"source_type": "inline", "inline": {"type": "object"}},
                "output_mapping": {},
            },
            "nodes": [
                {
                    "node_id": "group1",
                    "node_type": "group",
                    "dependencies": [],
                    "group_nodes": ["task1", "task2"],
                    "group_execution": "parallel",
                },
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
                },
                {
                    "node_id": "task2",
                    "node_type": "task",
                    "dependencies": [],
                    "agent_component": {
                        "input_schema": {"source_type": "file", "file_path": "task_input.json"},
                        "output_schema": {"source_type": "file", "file_path": "task_output.json"},
                        "system_prompt": {"source_type": "file", "file_path": "task/system.md"},
                    },
                    "input_mapping": {},
                },
            ],
        }

        workflow_input = {"text": "test"}
        result = engine.execute(workflow, workflow_input)

        # Group should execute both tasks in parallel
        assert result.success
        # Grouped tasks run only through the group, not as top-level nodes
        assert len(result.node_results) == 1
        group_result = result.node_results["group1"]
        assert group_result.success
        assert group_result.metadata.get("sub_node_count") == 2
        assert set(group_result.output) == {"task1", "task2"}

    @staticmethod
    def _sequential_group_workflow(members: list, extra_nodes: list) -> dict:
        """A workflow whose sequential group runs members, then task2 (depending on task1).

        Nodes fail on the first error (no retries), so each LLM call is one node run.
        """
        task = {
            "node_type": "task",
            "agent_component": {
                "input_schema": {"source_type": "file", "file_path": "task_input.json"},
                "output_schema": {"source_type": "file", "file_path": "task_output.json"},
                "system_prompt": {"source_type": "file", "file_path": "task/system.md"},
            },
            "input_mapping": {},
        }
        return {
            "workflow_id": "group_failure_workflow",
            "workflow_name": "Group Failure Workflow",
            "version": "1.0",
            "execution_strategy": "sequential",
            "global_config": {"default_error_handling": {"strategy": "fail"}},
            "workflow_input": {
                "schema": {
                    "source_type": "inline",
                    "inline": {"type": "object", "properties": {"text": {"type": "string"}}},
                },
            },
            "workflow_output": {
                "schema": {"source_type": "inline", "inline": {"type": "object"}},
                "output_mapping": {},
            },
            "nodes": [
                {
                    "node_id": "group1",
                    "node_type": "group",
                    "dependencies": [],
                    "group_nodes": [*members, "task2"],
                    "group_execution": "sequential",
                },
                *[{**task, **node} for node in extra_nodes],
                {**task, "node_id": "task2", "dependencies": ["task1"]},
            ],
        }

    def test_sequential_group_stops_after_failed_member(self, engine):
        """A failed member stops a sequential group: later members don't run."""
        llm = engine._llm_client.chat.completions.create
        llm.side_effect = Exception("Simulated failure")
        workflow = self._sequential_group_workflow(
            ["inner"],
            [
                {
                    "node_id": "inner",
                    "node_type": "group",
                    "group_nodes": ["task1"],
                    "group_execution": "parallel",
                },
                {"node_id": "task1"},
            ],
        )

        result = engine.execute(workflow, {"text": "test"})

        assert not result.success
        group_result = result.node_results["group1"]
        assert not group_result.success
        assert group_result.error.startswith("Node 'task1' (task) execution failed: ")
        # Only task1 called the LLM; task2 never ran
        assert llm.call_count == 1

    def test_sequential_group_continues_after_graceful_failure(self, engine):
        """A can_fail_gracefully member's failure doesn't stop a sequential group."""
        llm = engine._llm_client.chat.completions.create
        llm.side_effect = [Exception("Simulated failure"), llm.return_value]
        workflow = self._sequential_group_workflow(
            ["inner"],
            [
                {
                    "node_id": "inner",
                    "node_type": "group",
                    "group_nodes": ["task1"],
                    "group_execution": "parallel",
                    "orchestration_hints": {"can_fail_gracefully": True},
                },
                {"node_id": "task1"},
            ],
        )

        result = engine.execute(workflow, {"text": "test"})

        # The group goes on without inner and succeeds
        assert result.success
        assert result.node_results["group1"].output == {"task2": {"result": "processed"}}
        assert llm.call_count == 2
        assert result.metadata["intermediate_outputs"]["task2"] == {"result": "processed"}

    def test_sequential_group_stops_after_critical_member(self, engine, monkeypatch):
        """critical_for_success overrides can_fail_gracefully in a sequential group."""
        # The validator rejects both hints; bypass it to check the engine's own rule
        monkeypatch.setattr(engine._validator, "validate_orchestration_hints", lambda _: (True, []))
        llm = engine._llm_client.chat.completions.create
        llm.side_effect = [Exception("Simulated failure"), llm.return_value]
        workflow = self._sequential_group_workflow(
            ["inner"],
            [
                {
                    "node_id": "inner",
                    "node_type": "group",
                    "group_nodes": ["task1"],
                    "group_execution": "parallel",
                    "orchestration_hints": {
                        "can_fail_gracefully": True,
                        "critical_for_success": True,
                    },
                },
                {"node_id": "task1"},
            ],
        )

        result = engine.execute(workflow, {"text": "test"})

        assert not result.success
        assert not result.node_results["group1"].success
        # task2 never ran
        assert llm.call_count == 1

    def test_group_node_with_unknown_strategy_defaults_to_sequential(self, engine):
        """Test group node with unknown strategy defaults to sequential."""
        workflow = {
            "workflow_id": "group_unknown_strategy_workflow",
            "workflow_name": "Group Unknown Strategy Workflow",
            "version": "1.0",
            "execution_strategy": "sequential",
            "workflow_input": {
                "schema": {
                    "source_type": "inline",
                    "inline": {"type": "object", "properties": {"text": {"type": "string"}}},
                },
            },
            "workflow_output": {
                "schema": {"source_type": "inline", "inline": {"type": "object"}},
                "output_mapping": {},
            },
            "nodes": [
                {
                    "node_id": "group1",
                    "node_type": "group",
                    "dependencies": [],
                    "group_nodes": ["task1"],
                    "group_execution": "unknown_strategy",
                },
                {
                    "node_id": "task1",
                    "node_type": "task",
                    "dependencies": [],
                    "agent_component": {
                        "input_schema": {"source_type": "file", "file_path": "task_input.json"},
                        "output_schema": {"source_type": "file", "file_path": "task_output.json"},
                        "system_prompt": {"source_type": "file", "file_path": "task/system.md"},
                    },
                    "input_mapping": {"text": {"from": "workflow_input.text"}},
                },
            ],
        }

        workflow_input = {"text": "test"}
        result = engine.execute(workflow, workflow_input)

        # Should default to sequential and execute successfully
        assert result.success
        assert len(result.node_results) == 1
        assert result.node_results["group1"].output == {"task1": {"result": "processed"}}

    def test_input_validation_error_path(self, engine):
        """Test workflow input validation error handling."""
        workflow = {
            "workflow_id": "validation_error_workflow",
            "workflow_name": "Validation Error Workflow",
            "version": "1.0",
            "execution_strategy": "sequential",
            "workflow_input": {
                "schema": {
                    "source_type": "inline",
                    "inline": {
                        "type": "object",
                        "required": ["required_field"],
                        "properties": {
                            "required_field": {"type": "string"},
                        },
                    },
                },
            },
            "workflow_output": {
                "schema": {"source_type": "inline", "inline": {"type": "object"}},
                "output_mapping": {},
            },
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
                },
            ],
        }

        # Missing required field
        workflow_input = {"text": "test"}
        result = engine.execute(workflow, workflow_input)

        # Should fail validation
        assert not result.success
        assert "validation" in result.error.lower() or "required" in result.error.lower()

    def test_sequential_with_can_fail_gracefully_stops(self, engine, mock_llm_client):
        """Test sequential execution stops when can_fail_gracefully is False."""
        # Make the first task fail
        mock_llm_client.chat.completions.create.side_effect = Exception("Task failed")

        workflow = {
            "workflow_id": "sequential_stop_workflow",
            "workflow_name": "Sequential Stop Workflow",
            "version": "1.0",
            "execution_strategy": "sequential",
            "workflow_input": {
                "schema": {
                    "source_type": "inline",
                    "inline": {"type": "object", "properties": {"text": {"type": "string"}}},
                },
            },
            "workflow_output": {
                "schema": {"source_type": "inline", "inline": {"type": "object"}},
                "output_mapping": {},
            },
            "nodes": [
                {
                    "node_id": "task1",
                    "node_type": "task",
                    "dependencies": [],
                    "orchestration_hints": {
                        "can_fail_gracefully": False,
                    },
                    "agent_component": {
                        "input_schema": {"source_type": "file", "file_path": "task_input.json"},
                        "output_schema": {"source_type": "file", "file_path": "task_output.json"},
                        "system_prompt": {"source_type": "file", "file_path": "task/system.md"},
                    },
                    "input_mapping": {},
                },
                {
                    "node_id": "task2",
                    "node_type": "task",
                    "dependencies": [],
                    "agent_component": {
                        "input_schema": {"source_type": "file", "file_path": "task_input.json"},
                        "output_schema": {"source_type": "file", "file_path": "task_output.json"},
                        "system_prompt": {"source_type": "file", "file_path": "task/system.md"},
                    },
                    "input_mapping": {},
                },
            ],
        }

        workflow_input = {"text": "test"}
        result = engine.execute(workflow, workflow_input)

        # First task should fail and stop execution
        assert len(result.node_results) == 1
        assert result.nodes_failed == 1
        assert not result.node_results["task1"].success
        # task2 should not be executed
        assert "task2" not in result.node_results

    def test_sequential_with_can_fail_gracefully_continues(self, engine, mock_llm_client):
        """Test sequential execution continues when can_fail_gracefully is True."""
        # Make the first task fail but allow continuation
        call_count = [0]

        def side_effect(*args, **kwargs):
            call_count[0] += 1
            if call_count[0] <= 3:  # task1 exhausts its 3 default retries
                raise Exception("Task failed")
            # Second call succeeds
            response = Mock()
            response.choices = [Mock()]
            response.choices[0].message.content = json.dumps({"result": "processed"})
            response.usage = Mock()
            response.usage.total_tokens = 100
            return response

        mock_llm_client.chat.completions.create.side_effect = side_effect

        workflow = {
            "workflow_id": "sequential_continue_workflow",
            "workflow_name": "Sequential Continue Workflow",
            "version": "1.0",
            "execution_strategy": "sequential",
            "workflow_input": {
                "schema": {
                    "source_type": "inline",
                    "inline": {"type": "object", "properties": {"text": {"type": "string"}}},
                },
            },
            "workflow_output": {
                "schema": {"source_type": "inline", "inline": {"type": "object"}},
                "output_mapping": {},
            },
            "nodes": [
                {
                    "node_id": "task1",
                    "node_type": "task",
                    "dependencies": [],
                    "orchestration_hints": {
                        "can_fail_gracefully": True,
                    },
                    "agent_component": {
                        "input_schema": {"source_type": "file", "file_path": "task_input.json"},
                        "output_schema": {"source_type": "file", "file_path": "task_output.json"},
                        "system_prompt": {"source_type": "file", "file_path": "task/system.md"},
                    },
                    "input_mapping": {},
                },
                {
                    "node_id": "task2",
                    "node_type": "task",
                    "dependencies": [],
                    "agent_component": {
                        "input_schema": {"source_type": "file", "file_path": "task_input.json"},
                        "output_schema": {"source_type": "file", "file_path": "task_output.json"},
                        "system_prompt": {"source_type": "file", "file_path": "task/system.md"},
                    },
                    "input_mapping": {},
                },
            ],
        }

        workflow_input = {"text": "test"}
        result = engine.execute(workflow, workflow_input)

        # Both tasks should be attempted
        assert len(result.node_results) == 2
        assert not result.node_results["task1"].success
        assert result.node_results["task2"].success
        # Verify can_fail_gracefully metadata was added
        assert result.node_results["task1"].metadata.get("can_fail_gracefully") is True

    def test_get_workflow_schema(self, engine):
        """Test getting workflow schema."""
        schema = engine.get_workflow_schema()
        assert schema is not None
        assert isinstance(schema, dict)


class TestDefaultModel:
    """default_model is used only when nothing else chooses a model (issue #127)."""

    @staticmethod
    def _run(workflow, **engine_kwargs):
        from agent_framework.tests.test_auto_injection_scope import Recorder

        recorder = Recorder()
        result = WorkflowEngine(llm_client=recorder.client, **engine_kwargs).execute(workflow, {})
        return recorder, result

    def test_used_when_nothing_chooses_a_model(self):
        from agent_framework.tests.test_auto_injection_scope import _node, _workflow

        recorder, result = self._run(
            _workflow(_node("single_answer", [])), default_model="local-model"
        )
        assert result.success, result.error
        assert recorder.models["single_answer"] == ["local-model"]
        assert result.node_results["single_answer"].metadata["model"] == "local-model"

    def test_selected_model_wins(self):
        from agent_framework.tests.test_auto_injection_scope import _node, _workflow

        node = _node("single_answer", [])
        node["agent_component"]["model_requirements"]["selected_model"] = "explicit-model"
        recorder, result = self._run(_workflow(node), default_model="local-model")
        assert result.success, result.error
        assert recorder.models["single_answer"] == ["explicit-model"]

    def test_recommended_model_wins(self):
        from agent_framework.tests.test_auto_injection_scope import (
            RECOMMENDED,
            _node,
            _workflow,
        )

        workflow = _workflow(
            _node("recommend", [], recommender=True), _node("answer", ["recommend"])
        )
        recorder, result = self._run(workflow, default_model="local-model")
        assert result.success, result.error
        assert recorder.models["recommend"] == ["local-model"]
        assert recorder.models["answer"] == [RECOMMENDED]

    def test_registry_selected_model_wins(self, tmp_path):
        from agent_framework.core import ModelRegistry
        from agent_framework.tests.test_auto_injection_scope import _node, _workflow
        from agent_framework.tests.test_workflow_build import _registry_model

        db_path = str(tmp_path / "models.db")
        with ModelRegistry(db_path=db_path) as registry:
            registry.add_models([_registry_model("registry-model")])
        recorder, result = self._run(
            _workflow(_node("single_answer", [])),
            default_model="local-model",
            model_registry_path=db_path,
        )
        assert result.success, result.error
        assert recorder.models["single_answer"] == ["registry-model"]

    def test_build_uses_default_model(self):
        from agent_framework.core import get_workflow_builder_definition
        from agent_framework.tests.test_workflow_build import (
            CLARIFIER_OUTPUT,
            MODELS,
            builder_responder,
            scripted_llm,
        )

        client = scripted_llm(
            get_workflow_builder_definition(), builder_responder(["RICE", "Chain-of-Thought"])
        )
        result = WorkflowEngine(llm_client=client, default_model="builder-model").build(
            CLARIFIER_OUTPUT, available_models=MODELS
        )
        assert result.success, result.error
        models = {call.kwargs["model"] for call in client.chat.completions.create.call_args_list}
        assert models == {"builder-model"}

    def test_no_model_fails_the_node_naming_it(self):
        from agent_framework.tests.test_auto_injection_scope import _node, _workflow

        recorder, result = self._run(_workflow(_node("single_answer", [])))
        assert not result.success
        assert recorder.models == {}  # no request was sent
        error = result.node_results["single_answer"].error
        for text in (
            "Node 'single_answer'",
            "selected_model",
            "default_model",
            "llm_parameters['model']",
        ):
            assert text in error
            assert text in result.error

    def test_invalid_default_model(self):
        with pytest.raises(AssertionError, match="default_model"):
            WorkflowEngine(llm_client=Mock(spec=OpenAI), default_model=" ")


class TestSuggestedModelWithoutRegistry:
    """Without a registry, suggested_model is used unvalidated (issue #129)."""

    @staticmethod
    def _run(node_suggested=None, global_suggested=None, selected=None, **engine_kwargs):
        from agent_framework.tests.test_auto_injection_scope import Recorder, _node, _workflow

        node = _node("single_answer", [])
        reqs = node["agent_component"]["model_requirements"]
        if node_suggested:
            reqs["suggested_model"] = node_suggested
        if selected:
            reqs["selected_model"] = selected
        workflow = _workflow(node)
        if global_suggested:
            workflow["global_config"] = {
                "default_model_requirements": {
                    "required_capabilities": ["json_output"],
                    "reasoning_depth": "basic",
                    "suggested_model": global_suggested,
                }
            }
        recorder = Recorder()
        result = WorkflowEngine(llm_client=recorder.client, **engine_kwargs).execute(workflow, {})
        assert result.success, result.error
        return recorder.models["single_answer"]

    def test_node_suggested_model_is_used(self, caplog):
        with caplog.at_level(logging.INFO, logger="agent_framework.core.node_executor"):
            models = self._run(node_suggested="node-model", global_suggested="global-model")
        assert models == ["node-model"]
        assert "could not be checked against the model requirements" in caplog.text

    def test_global_suggested_model_is_used(self):
        assert self._run(global_suggested="global-model") == ["global-model"]

    def test_selected_model_wins(self):
        assert self._run(node_suggested="node-model", selected="explicit-model") == [
            "explicit-model"
        ]

    def test_suggested_model_beats_default_model(self):
        models = self._run(node_suggested="node-model", default_model="local-model")
        assert models == ["node-model"]


class TestTimeoutEnforcement:
    """Workflow, node and constraint timeouts bound running nodes (#114)."""

    CONSTRAINTS = {
        "domain": None,
        "tone": None,
        "audience": None,
        "token_budget": None,
        "other_constraints": [],
    }

    @pytest.fixture
    def client(self):
        client = Mock(spec=OpenAI)
        response = Mock()
        response.choices = [Mock()]
        response.choices[0].message.content = '{"result": "ok"}'
        response.usage = Mock(total_tokens=10)
        client.chat.completions.create.return_value = response
        return client

    @staticmethod
    def _task(node_id, **extra):
        return {
            "node_id": node_id,
            "node_type": "task",
            "dependencies": [],
            "agent_component": {
                "input_schema": {"source_type": "inline", "inline": {"type": "object"}},
                "output_schema": {"source_type": "inline", "inline": {"type": "object"}},
                "system_prompt": {
                    "source_type": "inline",
                    "inline": "Process the input (timeout test prompt, padded to minimum length)",
                },
                "model_requirements": {
                    "required_capabilities": ["instruction_following"],
                    "reasoning_depth": "basic",
                },
            },
            "input_mapping": {},
            **extra,
        }

    @staticmethod
    def _workflow(nodes, **extra):
        return {
            "workflow_id": "timeouts",
            "workflow_name": "Timeouts",
            "version": "1.0.0",
            "execution_strategy": "sequential",
            "workflow_input": {"schema": {"source_type": "inline", "inline": {"type": "object"}}},
            "workflow_output": {"schema": {"source_type": "inline", "inline": {"type": "object"}}},
            "nodes": nodes,
            **extra,
        }

    @staticmethod
    def _request_timeouts(client):
        return [call.kwargs["timeout"] for call in client.chat.completions.create.call_args_list]

    def test_node_timeout_is_passed_to_the_request(self, client):
        engine = WorkflowEngine(default_model="gpt-4", llm_client=client)
        node = self._task("task1", timeout={"value": 2000, "unit": "milliseconds"})
        result = engine.execute(self._workflow([node]), {})
        assert result.success
        [timeout] = self._request_timeouts(client)
        assert 1.5 < timeout <= 2

    def test_workflow_budget_bounds_the_request(self, client):
        engine = WorkflowEngine(default_model="gpt-4", llm_client=client)
        workflow = self._workflow(
            [self._task("task1")],
            global_config={"workflow_timeout": {"value": 1, "unit": "minutes"}},
        )
        assert engine.execute(workflow, {}).success
        [timeout] = self._request_timeouts(client)
        assert 50 < timeout <= 60

    def test_request_timeout_fails_the_node_through_error_handling(self, client):
        client.chat.completions.create.side_effect = openai.APITimeoutError(
            request=httpx.Request("POST", "http://llm")
        )
        engine = WorkflowEngine(default_model="gpt-4", llm_client=client)
        node = self._task(
            "task1",
            timeout={"value": 1, "unit": "seconds"},
            error_handling={"strategy": "skip", "max_retries": 1},
        )
        result = engine.execute(self._workflow([node]), {})
        assert result.success
        metadata = result.node_results["task1"].metadata
        assert "timed out" in metadata["skipped_due_to_error"].lower()
        assert client.chat.completions.create.call_count == 2

    def test_slow_attempt_fails_and_is_retried_within_the_limit(self, client):
        response = client.chat.completions.create.return_value

        def slow(**kwargs):
            time.sleep(0.15)  # a client that does not honor the timeout
            return response

        client.chat.completions.create.side_effect = slow
        engine = WorkflowEngine(default_model="gpt-4", llm_client=client)
        node = self._task(
            "task1",
            timeout={"value": 0.1, "unit": "seconds"},
            error_handling={"strategy": "retry", "max_retries": 1},
        )
        result = engine.execute(self._workflow([node]), {})
        assert not result.success
        error = result.node_results["task1"].error
        assert "task1" in error and "timeout of 0.1s" in error
        # One request per attempt: the limit applies per attempt, not overall
        assert client.chat.completions.create.call_count == 2

    def test_loop_stops_when_the_workflow_budget_is_used_up(self, client):
        response = client.chat.completions.create.return_value

        def slow(**kwargs):
            time.sleep(0.1)
            return response

        client.chat.completions.create.side_effect = slow
        engine = WorkflowEngine(default_model="gpt-4", llm_client=client)
        loop = {
            "node_id": "repeat",
            "node_type": "loop",
            "dependencies": [],
            "loop_config": {
                "condition_type": "count",
                "count": 20,
                "max_iterations": 20,
                "loop_body": ["body"],
            },
        }
        workflow = self._workflow([loop, self._task("body")])
        result = engine.execute(workflow, {}, timeout_seconds=0.35)
        assert not result.success
        assert "timed out" in result.error.lower()
        assert client.chat.completions.create.call_count <= 4
        timeouts = self._request_timeouts(client)
        assert timeouts == sorted(timeouts, reverse=True) and timeouts[0] <= 0.35

    @pytest.mark.parametrize(
        ("options", "own", "expected"),
        [
            ({}, None, 1800),  # built-in
            ({"default_timeout_seconds": 500}, None, 500),
            ({"default_timeout_seconds": 500}, 60, 60),  # the workflow's own wins
            ({"default_timeout_seconds": 500, "timeout_override_seconds": 900}, None, 900),
            ({"timeout_override_seconds": 900}, 60, 900),  # longer
            ({"timeout_override_seconds": 20}, 60, 20),  # or shorter
        ],
    )
    def test_workflow_timeout_precedence(self, client, options, own, expected):
        default = {k: v for k, v in options.items() if k == "default_timeout_seconds"}
        limits = RunLimits(**{k: v for k, v in options.items() if k not in default})
        engine = WorkflowEngine(default_model="gpt-4", llm_client=client, limits=limits, **default)
        config = {"workflow_timeout": {"value": own, "unit": "seconds"}} if own else {}
        workflow = self._workflow([self._task("task1")], global_config=config)
        assert engine.execute(workflow, {}).success
        assert engine.execute(workflow, {}, timeout_seconds=10).success  # the call's wins
        first, second = self._request_timeouts(client)
        assert expected - 5 < first <= expected
        assert 5 < second <= 10

    @pytest.mark.parametrize(
        ("options", "own", "constraint", "expected"),
        [
            ({"default_node_timeout_seconds": 100}, None, None, 100),
            ({"default_node_timeout_seconds": 100}, 200, None, 200),
            ({"default_node_timeout_seconds": 100}, None, 300, 300),
            ({"node_timeout_override_seconds": 900}, 60, 30, 900),
            (
                {"default_node_timeout_seconds": 100, "node_timeout_override_seconds": 20},
                None,
                None,
                20,
            ),
        ],
    )
    def test_node_timeout_precedence(self, client, options, own, constraint, expected):
        limits = RunLimits(**options)
        engine = WorkflowEngine(default_model="gpt-4", llm_client=client, limits=limits)
        timeout = {"timeout": {"value": own, "unit": "seconds"}} if own else {}
        constraints = dict(self.CONSTRAINTS)
        if constraint:
            constraints["max_node_execution_time_seconds"] = constraint
        workflow = self._workflow(
            [self._task("task1", **timeout)], inherited_constraints=constraints
        )
        assert engine.execute(workflow, {}).success
        [sent] = self._request_timeouts(client)
        assert expected - 5 < sent <= expected

    @pytest.mark.parametrize("option", ["default_node_timeout", "node_timeout_override"])
    def test_node_settings_leave_containers_alone(self, client, option):
        """A limit meant for one LLM step doesn't cut off the loop around the steps."""
        response = client.chat.completions.create.return_value

        def slow(**kwargs):
            time.sleep(0.4)
            return response

        client.chat.completions.create.side_effect = slow
        engine = WorkflowEngine(
            default_model="gpt-4", llm_client=client, limits=RunLimits(**{f"{option}_seconds": 1})
        )
        loop = {
            "node_id": "repeat",
            "node_type": "loop",
            "dependencies": [],
            "loop_config": {
                "condition_type": "count",
                "count": 4,
                "max_iterations": 4,
                "loop_body": ["body"],
            },
        }
        result = engine.execute(self._workflow([loop, self._task("body")]), {})
        assert result.success, result.error
        assert client.chat.completions.create.call_count == 4

    @pytest.mark.parametrize(
        "option",
        [
            "default_node_timeout_seconds",
            "timeout_override_seconds",
            "node_timeout_override_seconds",
        ],
    )
    def test_timeout_options_are_positive(self, client, option):
        with pytest.raises(AssertionError, match=option):
            WorkflowEngine(llm_client=client, limits=RunLimits(**{option: 0}))

    def test_typed_constraint_limits_each_attempt(self, client, caplog):
        engine = WorkflowEngine(default_model="gpt-4", llm_client=client)
        constraints = {**self.CONSTRAINTS, "max_node_execution_time_seconds": 3}
        workflow = self._workflow([self._task("task1")], inherited_constraints=constraints)
        with caplog.at_level(logging.WARNING):
            result = engine.execute(workflow, {})
        assert result.success
        assert result.node_results["task1"].metadata["max_execution_time_seconds"] == 3
        [timeout] = self._request_timeouts(client)
        assert 2.5 < timeout <= 3
        assert "deprecated" not in caplog.text

    def test_free_text_constraint_still_works_with_a_warning(self, client, caplog):
        engine = WorkflowEngine(default_model="gpt-4", llm_client=client)
        constraints = {
            **self.CONSTRAINTS,
            "other_constraints": ["max_node_execution_time_seconds: 3"],
        }
        workflow = self._workflow([self._task("task1")], inherited_constraints=constraints)
        with caplog.at_level(logging.WARNING):
            result = engine.execute(workflow, {})
        assert result.success
        [timeout] = self._request_timeouts(client)
        assert 2.5 < timeout <= 3
        assert "deprecated" in caplog.text

    def test_smallest_limit_wins(self, client):
        engine = WorkflowEngine(default_model="gpt-4", llm_client=client)
        constraints = {**self.CONSTRAINTS, "max_node_execution_time_seconds": 30}
        node = self._task("task1", timeout={"value": 1, "unit": "minutes"})
        workflow = self._workflow([node], inherited_constraints=constraints)
        assert engine.execute(workflow, {}, timeout_seconds=100).success
        [timeout] = self._request_timeouts(client)
        assert 25 < timeout <= 30


class TestConstraintEnforcement:
    """token_budget is enforced; domain, tone and audience go into the prompt (#119)."""

    CONSTRAINTS = TestTimeoutEnforcement.CONSTRAINTS
    _task = staticmethod(TestTimeoutEnforcement._task)
    _workflow = staticmethod(TestTimeoutEnforcement._workflow)

    @pytest.fixture
    def client(self):
        client = Mock(spec=OpenAI)
        response = Mock()
        response.choices = [Mock()]
        response.choices[0].message.content = '{"result": "ok"}'
        response.usage = Mock(total_tokens=10)
        client.chat.completions.create.return_value = response
        return client

    def _run(self, client, nodes, **constraints):
        engine = WorkflowEngine(default_model="gpt-4", llm_client=client)
        workflow = self._workflow(nodes, inherited_constraints={**self.CONSTRAINTS, **constraints})
        return engine.execute(workflow, {})

    @staticmethod
    def _requests(client):
        return [call.kwargs for call in client.chat.completions.create.call_args_list]

    def test_token_budget_caps_max_tokens(self, client):
        nodes = [self._task("task1"), self._task("task2"), self._task("task3")]
        nodes[0]["agent_component"]["execution_config"] = {"max_tokens": 5000}
        nodes[2]["agent_component"]["execution_config"] = {"max_tokens": 200}
        result = self._run(client, nodes, token_budget=1000)
        assert result.success
        # Capped at the tokens left (10 used per node); a smaller max_tokens stays
        assert [r["max_tokens"] for r in self._requests(client)] == [1000, 990, 200]
        assert result.metadata["tokens_used"] == 30
        assert "token_budget_exhausted" not in result.metadata

    def test_label_budget_is_not_enforced(self, client):
        result = self._run(client, [self._task("task1")], token_budget="tight")
        assert result.success
        assert "max_tokens" not in self._requests(client)[0]
        assert "tokens_used" not in result.metadata

    @pytest.mark.parametrize(
        ("options", "own", "expected"),
        [
            ({}, None, None),  # not sent
            ({"default_max_tokens": 500}, None, 500),
            ({"default_max_tokens": 500}, 900, 900),  # the node's own wins
            ({"default_max_tokens": 500, "max_tokens_override": 700}, None, 700),
            ({"max_tokens_override": 9000}, 900, 9000),  # higher
            ({"max_tokens_override": 200}, 900, 200),  # or lower
            ({"max_tokens_override": 9000, "token_budget_override": 1000}, 900, 1000),
        ],
    )
    def test_max_tokens_precedence(self, client, options, own, expected):
        limits = RunLimits(**options)
        engine = WorkflowEngine(default_model="gpt-4", llm_client=client, limits=limits)
        node = self._task("task1")
        if own:
            node["agent_component"]["execution_config"] = {"max_tokens": own}
        assert engine.execute(self._workflow([node]), {}).success
        assert self._requests(client)[0].get("max_tokens") == expected

    def test_default_max_tokens_yields_to_the_global_config(self, client):
        engine = WorkflowEngine(
            default_model="gpt-4", llm_client=client, limits=RunLimits(default_max_tokens=500)
        )
        config = {"default_execution_config": {"max_tokens": 900}}
        workflow = self._workflow([self._task("task1")], global_config=config)
        assert engine.execute(workflow, {}).success
        assert self._requests(client)[0]["max_tokens"] == 900

    @pytest.mark.parametrize(
        ("registered", "reported", "expected"),
        [
            (None, None, 9000),  # unknown: sent as set, not lowered to an assumed limit
            (None, 6000, 6000),
            (4000, 6000, 4000),  # the registry's wins
            (20000, 6000, 9000),  # high enough
        ],
    )
    def test_override_is_lowered_to_a_known_output_limit(
        self, client, monkeypatch, tmp_path, registered, reported, expected
    ):
        from agent_framework.core import model_discovery
        from agent_framework.core.model_registry import ModelRegistry
        from agent_framework.tests.test_workflow_build import _registry_model

        entry = {"id": "m"}
        if reported:
            entry["top_provider"] = {"max_completion_tokens": reported}
        models = [model_discovery._record("m", model_discovery._openai_fields(entry))]
        cache = {("http://llm/v1", "k"): (time.monotonic(), models, "")}
        monkeypatch.setattr(model_discovery, "_cache", cache)
        client.base_url, client.api_key = "http://llm/v1", "k"
        options = {}
        if registered:
            options["model_registry_path"] = str(tmp_path / "registry.db")
            model = _registry_model("m")
            model["constraints"] = {**model.get("constraints", {}), "max_tokens_limit": registered}
            with ModelRegistry(db_path=options["model_registry_path"]) as registry:
                registry.add_models([model])
        engine = WorkflowEngine(
            default_model="m",
            llm_client=client,
            limits=RunLimits(max_tokens_override=9000),
            **options,
        )
        result = engine.execute(self._workflow([self._task("task1")]), {})
        assert result.success, result.error
        assert self._requests(client)[0]["max_tokens"] == expected

    @pytest.mark.parametrize(
        ("options", "own", "expected"),
        [
            ({"default_token_budget": 500}, None, 500),
            ({"default_token_budget": 500}, "generous", 500),  # a label is no budget
            ({"default_token_budget": 500}, 900, 900),
            ({"default_token_budget": 500, "token_budget_override": 700}, None, 700),
            ({"token_budget_override": 9000}, 900, 9000),
            ({"token_budget_override": 200}, "tight", 200),
        ],
    )
    def test_token_budget_precedence(self, client, options, own, expected):
        limits = RunLimits(**options)
        engine = WorkflowEngine(default_model="gpt-4", llm_client=client, limits=limits)
        constraints = {**self.CONSTRAINTS, "token_budget": own}
        workflow = self._workflow([self._task("task1")], inherited_constraints=constraints)
        result = engine.execute(workflow, {})
        assert result.success
        assert self._requests(client)[0]["max_tokens"] == expected
        assert result.metadata["tokens_used"] == 10

    def test_token_overrides_reach_child_runs_each_with_its_own_budget(self, client, tmp_path):
        child = {**self._workflow([self._task("inner")]), "workflow_id": "child"}
        (tmp_path / "child.json").write_text(json.dumps(child), encoding="utf-8")
        nodes = [
            self._task("first"),
            {
                "node_id": "sub",
                "node_type": "workflow",
                "dependencies": ["first"],
                "workflow_config": {"workflow": "child.json"},
            },
        ]
        engine = WorkflowEngine(
            default_model="gpt-4",
            llm_client=client,
            workflows_dir=tmp_path,
            limits=RunLimits(max_tokens_override=9000, token_budget_override=1000),
        )
        result = engine.execute(self._workflow(nodes), {})
        assert result.success, result.error
        assert [r["max_tokens"] for r in self._requests(client)] == [1000, 1000]

    @pytest.mark.parametrize(
        "option",
        [
            "default_max_tokens",
            "max_tokens_override",
            "default_token_budget",
            "token_budget_override",
        ],
    )
    def test_token_options_are_positive(self, client, option):
        with pytest.raises(AssertionError, match=option):
            WorkflowEngine(llm_client=client, limits=RunLimits(**{option: 0}))

    @pytest.mark.parametrize("strategy", ["sequential", "dag"])
    def test_exhausted_budget_stops_scheduling_and_keeps_outputs(self, client, strategy):
        nodes = [self._task("task1"), self._task("task2", dependencies=["task1"])]
        nodes.append(self._task("task3", dependencies=["task2"]))
        engine = WorkflowEngine(default_model="gpt-4", llm_client=client)
        workflow = self._workflow(
            nodes,
            execution_strategy=strategy,
            inherited_constraints={**self.CONSTRAINTS, "token_budget": 15},
        )
        result = engine.execute(workflow, {})
        assert client.chat.completions.create.call_count == 2
        assert [r["max_tokens"] for r in self._requests(client)] == [15, 5]
        assert not result.success
        assert result.metadata["token_budget_exhausted"] is True
        assert result.metadata["tokens_used"] == 20
        assert "Token budget of 15 tokens exhausted (20 used)" in result.error
        assert "'task3'" in result.error
        assert set(result.node_results) == {"task1", "task2"}
        assert result.node_results["task1"].output == {"result": "ok"}
        assert result.node_results["task2"].success

    def test_exhausted_budget_inside_a_loop_stops_it(self, client):
        loop = {
            "node_id": "repeat",
            "node_type": "loop",
            "dependencies": [],
            "loop_config": {
                "condition_type": "count",
                "count": 5,
                "max_iterations": 5,
                "loop_body": ["body"],
            },
        }
        node = self._task("body", error_handling={"strategy": "skip", "max_retries": 2})
        result = self._run(client, [loop, node], token_budget=25)
        # The fourth iteration is not started, retried or skipped
        assert client.chat.completions.create.call_count == 3
        assert not result.success
        assert result.metadata["token_budget_exhausted"] is True
        loop_result = result.node_results["repeat"]
        assert not loop_result.success
        assert loop_result.metadata["token_budget_exhausted"] is True
        assert result.error.count("Token budget") == 1

    def test_prompt_includes_the_constraints_that_are_set(self, client):
        self._run(client, [self._task("task1")], domain="legal", tone="formal")
        prompt = self._requests(client)[0]["messages"][0]["content"]
        assert "## Constraints\n- Domain: legal\n- Tone: formal" in prompt
        assert "Audience" not in prompt

    def test_prompt_has_no_constraints_section_without_them(self, client):
        self._run(client, [self._task("task1")])
        prompt = self._requests(client)[0]["messages"][0]["content"]
        assert "## Constraints" not in prompt


class TestModelEndpointRouting:
    """Each task node is sent to its model's endpoint (#128)."""

    URL_A = "http://user:secret@gpu-a:8001/v1"

    @staticmethod
    def _client(base_url, answer="ok"):
        response = Mock()
        response.choices = [Mock()]
        response.choices[0].message.content = json.dumps({"answer": answer})
        response.usage = Mock(total_tokens=3)
        client = Mock(spec=OpenAI)
        client.base_url = httpx.URL(base_url)
        client.chat.completions.create.return_value = response
        return client

    @staticmethod
    def _workflow(models):
        def task(index, model):
            return {
                "node_id": f"n{index}",
                "node_type": "task",
                "dependencies": [f"n{index - 1}"] if index else [],
                "agent_component": {
                    "input_schema": {"source_type": "inline", "inline": {"type": "object"}},
                    "output_schema": {"source_type": "inline", "inline": {"type": "object"}},
                    "system_prompt": {
                        "source_type": "inline",
                        "inline": "You are a routing test step. Answer with a JSON object.",
                    },
                    "model_requirements": {
                        "required_capabilities": ["json_output"],
                        "reasoning_depth": "basic",
                        "selected_model": model,
                    },
                },
                "input_mapping": {},
                "output_mapping": {"is_workflow_output": True, "consumed_by": []},
            }

        return {
            "workflow_id": "routing",
            "workflow_name": "Routing",
            "version": "1.0.0",
            "execution_strategy": "sequential",
            "workflow_input": {"schema": {"source_type": "inline", "inline": {"type": "object"}}},
            "workflow_output": {"schema": {"source_type": "inline", "inline": {"type": "object"}}},
            "nodes": [task(i, model) for i, model in enumerate(models)],
        }

    @pytest.fixture
    def registry_path(self, tmp_path):
        """A registry where model-a is served at URL_A and model-b has no endpoint."""
        from agent_framework.core.model_registry import ModelRegistry

        path = str(tmp_path / "models.db")
        base = {
            "basic_info": {},
            "capability_scores": {},
            "domain_tags": [],
            "performance_characteristics": {},
            "constraints": {},
        }
        with ModelRegistry(db_path=path) as registry:
            registry.add_model(
                {
                    **base,
                    "model_id": "model-a",
                    "deployment_config": {"endpoint_url": self.URL_A, "api_type": "openai"},
                }
            )
            registry.add_model({**base, "model_id": "model-b"})
            registry.add_model(
                {
                    **base,
                    "model_id": "model-c",
                    "deployment_config": {"endpoint_url": "http://tgi:9000", "api_type": "tgi"},
                }
            )
        return path

    @staticmethod
    def _calls(client):
        return [c.kwargs["model"] for c in client.chat.completions.create.call_args_list]

    def test_registry_endpoint_routing(self, registry_path):
        """model-a goes to a client for its endpoint_url, created once; others to the engine client."""
        from agent_framework.core import WorkflowStatusLogger

        engine_client = self._client("http://default:8000/v1")
        endpoint_client = self._client("http://gpu-a:8001/v1")
        engine_client.with_options.return_value = endpoint_client
        status = WorkflowStatusLogger()
        engine = WorkflowEngine(
            llm_client=engine_client,
            default_model="gpt-4",
            model_registry_path=registry_path,
            status_logger=status,
        )

        result = engine.execute(self._workflow(["model-a", "model-b", "model-a", "model-c"]), {})

        assert result.success, result.error
        assert self._calls(endpoint_client) == ["model-a", "model-a"]
        assert self._calls(engine_client) == ["model-b", "model-c"]
        engine_client.with_options.assert_called_once_with(base_url=self.URL_A)
        hosts = {"n0": "gpu-a:8001", "n1": "default:8000", "n2": "gpu-a:8001", "n3": "default:8000"}
        assert {n: r.metadata["endpoint_host"] for n, r in result.node_results.items()} == hosts
        nodes = plain(status.get_node_runs(result.metadata["run_id"]))
        assert {n["node_id"]: n["endpoint_host"] for n in nodes} == hosts

    def test_model_endpoints_override_registry(self, registry_path):
        """An explicit model_endpoints client wins over the registry's endpoint_url."""
        engine_client = self._client("http://default:8000/v1")
        explicit = self._client("http://explicit:7000/v1")
        engine = WorkflowEngine(
            llm_client=engine_client,
            default_model="gpt-4",
            model_registry_path=registry_path,
            model_endpoints={"model-a": explicit, "model-b": explicit},
        )

        result = engine.execute(self._workflow(["model-a", "model-b", "gpt-4"]), {})

        assert result.success, result.error
        assert self._calls(explicit) == ["model-a", "model-b"]
        assert self._calls(engine_client) == ["gpt-4"]
        engine_client.with_options.assert_not_called()
        assert result.node_results["n0"].metadata["endpoint_host"] == "explicit:7000"

    def test_non_openai_engine_client_falls_back(self, registry_path):
        """A duck-typed engine client cannot be re-pointed: every node uses it."""
        inner = self._client("http://default:8000/v1")
        engine_client = SimpleNamespace(chat=inner.chat)
        engine = WorkflowEngine(
            llm_client=engine_client, default_model="gpt-4", model_registry_path=registry_path
        )

        result = engine.execute(self._workflow(["model-a", "model-b"]), {})

        assert result.success, result.error
        assert self._calls(inner) == ["model-a", "model-b"]
        assert "endpoint_host" not in result.node_results["n0"].metadata

    def test_invalid_model_endpoints(self):
        with pytest.raises(TypeError, match="Invalid llm_client"):
            WorkflowEngine(
                llm_client=Mock(spec=OpenAI), default_model="gpt-4", model_endpoints={"m": object()}
            )
        with pytest.raises(
            AssertionError, match="Invalid model_endpoints key: ''. Must be non-empty str-type."
        ):
            WorkflowEngine(
                llm_client=Mock(spec=OpenAI),
                default_model="gpt-4",
                model_endpoints={"": Mock(spec=OpenAI)},
            )


class TestUserSchemaAndPromptDirectories:
    """schema_dirs/prompt_dirs: your own files next to the bundled ones (#163)."""

    @staticmethod
    def _project(tmp_path):
        import json as _json

        (tmp_path / "my_schemas").mkdir()
        (tmp_path / "my_schemas" / "answer.json").write_text(
            _json.dumps(
                {
                    "type": "object",
                    "required": ["answer"],
                    "properties": {"answer": {"type": "string"}},
                }
            )
        )
        (tmp_path / "my_prompts" / "support").mkdir(parents=True)
        (tmp_path / "my_prompts" / "support" / "system.md").write_text(
            "You answer support questions briefly and return a JSON object with an answer field."
        )
        from agent_framework.tests.test_example_workflows import EXAMPLES_DIR

        workflow = _json.loads((EXAMPLES_DIR / "single_task_summary.json").read_text())
        component = workflow["nodes"][0]["agent_component"]
        component["output_schema"] = {"source_type": "file", "file_path": "answer.json"}
        component["system_prompt"] = {"source_type": "file", "file_path": "support/system.md"}
        return workflow

    def test_files_in_your_directories_validate_and_run(self, tmp_path):
        import json as _json
        from unittest.mock import MagicMock

        workflow = self._project(tmp_path)
        llm = MagicMock()
        response = MagicMock()
        response.choices = [MagicMock()]
        response.choices[0].message.content = _json.dumps({"answer": "ok"})
        response.usage = MagicMock(total_tokens=3)
        llm.chat.completions.create.return_value = response
        engine = WorkflowEngine(
            llm_client=llm,
            default_model="gpt-4",
            schema_dirs=[tmp_path / "my_schemas"],
            prompt_dirs=[tmp_path / "my_prompts"],
        )

        assert engine.validate(workflow) == (True, [])
        result = engine.execute(workflow, workflow["workflow_input"]["examples"][0])

        assert result.success, result.error
        assert result.output == {"answer": "ok"}
        prompt = str(llm.chat.completions.create.call_args.kwargs["messages"])
        assert "You answer support questions briefly" in prompt

    def test_loaders_and_directories_are_exclusive(self, tmp_path):
        from unittest.mock import MagicMock

        from agent_framework.core import SchemaLoader

        with pytest.raises(ValueError, match="schema_loader or schema_dirs"):
            WorkflowEngine(
                llm_client=MagicMock(), schema_loader=SchemaLoader(), schema_dirs=[tmp_path]
            )


class TestPreflight:
    """preflight() reports what would stop execute() before any node runs (#169)."""

    @staticmethod
    def _workflow() -> dict:
        from agent_framework.tests.test_example_workflows import EXAMPLES_DIR

        with open(EXAMPLES_DIR / "simple_sequential_workflow.json", encoding="utf-8") as f:
            return json.load(f)  # type: ignore[no-any-return]

    def test_a_runnable_workflow_has_no_problems(self) -> None:
        workflow = self._workflow()
        engine = WorkflowEngine(llm_client=Mock(spec=OpenAI))
        assert engine.preflight(workflow, workflow["workflow_input"]["examples"][0]) == []

    def test_reports_definition_hook_tool_and_input_problems(self) -> None:
        engine = WorkflowEngine(llm_client=Mock(spec=OpenAI))
        workflow = self._workflow()
        example = workflow["workflow_input"]["examples"][0]

        assert engine.preflight(workflow, {})[0].startswith("Input validation")
        workflow["hooks"] = {"on_start": "notify"}
        assert "unknown function 'notify'" in engine.preflight(workflow, example)[0]
        del workflow["hooks"]
        workflow["nodes"][0]["agent_component"]["tools"] = [{"server": "calc", "tool": "add"}]
        assert "MCP server 'calc'" in engine.preflight(workflow, example)[0]
        workflow["nodes"][0]["dependencies"] = ["nowhere"]
        assert any("nowhere" in error for error in engine.preflight(workflow, example))


# ------------------------------------------------ branch outputs under the branch's own ID


def _branching_workflow(container: dict) -> dict:
    """A count loop whose body is a container (conditional or switch) running ``step``.

    ``step`` maps its own previous output, and ``last_step`` reads it after the loop.
    """
    schema = {
        "type": "object",
        "required": ["turn"],
        "properties": {"turn": {"type": "integer"}, "previous": {}},
    }
    inline = {"source_type": "inline", "inline": schema}
    return {
        "workflow_id": "branches",
        "workflow_name": "Branches",
        "version": "1.0.0",
        "execution_strategy": "dag",
        "workflow_input": {"schema": {"source_type": "inline", "inline": {"type": "object"}}},
        "workflow_output": {
            "schema": {"source_type": "inline", "inline": {"type": "object"}},
            "source_nodes": ["last_step"],
        },
        "nodes": [
            {
                "node_id": "turns",
                "node_type": "loop",
                "dependencies": [],
                "loop_config": {
                    "condition_type": "count",
                    "count": 2,
                    "max_iterations": 2,
                    "loop_body": ["route", "step"],
                },
            },
            {"node_id": "route", "dependencies": [], **container},
            {
                "node_id": "step",
                "node_type": "task",
                "dependencies": [],
                "input_mapping": {
                    "previous": {"from": "step.output", "optional": True},
                },
                "agent_component": {
                    "input_schema": {
                        "source_type": "inline",
                        "inline": {"type": "object", "properties": {"previous": {}}},
                    },
                    "output_schema": inline,
                    "system_prompt": {
                        "source_type": "inline",
                        "inline": "Count the turns of this loop: answer with the turn number, starting at one, as JSON.",
                    },
                    "model_requirements": {
                        "required_capabilities": ["json_output"],
                        "reasoning_depth": "basic",
                    },
                },
            },
            {
                "node_id": "last_step",
                "node_type": "aggregator",
                "dependencies": ["turns", "step"],
                "aggregation_config": {"strategy": "first_success", "source_nodes": ["step"]},
            },
        ],
    }


@pytest.mark.parametrize(
    "container",
    [
        {"node_type": "conditional", "conditional_config": {"condition": "", "if_true": "step"}},
        {
            "node_type": "switch",
            "switch_config": {
                "switch_field": "workflow_input.kind",
                "cases": {},
                "default": "step",
            },
        },
    ],
    ids=["conditional", "switch"],
)
def test_a_branch_output_is_stored_under_the_branch_node_id(container: dict) -> None:
    inputs = []

    def create(**kwargs):
        inputs.append(kwargs["messages"][-1]["content"])
        response = Mock()
        response.choices = [Mock()]
        response.choices[0].message.content = json.dumps({"turn": len(inputs)})
        response.choices[0].message.tool_calls = None
        response.usage = Mock(total_tokens=1)
        return response

    client = Mock()
    client.chat.completions.create.side_effect = create
    engine = WorkflowEngine(llm_client=client, default_model="m")

    result = engine.execute(_branching_workflow(container), {"kind": "any"})

    assert result.success, result.error
    assert result.output == {"turn": 2}  # readable after the loop, as step.output
    assert '"turn": 1' in inputs[1]  # the second turn saw the first one's output


def test_limits_are_one_argument_and_the_old_ones_still_work() -> None:
    limits = RunLimits(max_tokens_override=100, default_token_budget=5)
    assert WorkflowEngine(limits=limits)._limits == limits
    with pytest.warns(DeprecationWarning, match=r"max_tokens_override: pass limits=RunLimits"):
        assert WorkflowEngine(max_tokens_override=100)._limits.max_tokens_override == 100
    with pytest.raises(ValueError, match="Pass limits or max_tokens_override, not both"):
        WorkflowEngine(limits=limits, max_tokens_override=1)
    with pytest.raises(AssertionError, match="limits"):
        WorkflowEngine(limits={"max_tokens_override": 1})  # type: ignore[arg-type]


def test_arguments_by_position_still_work_with_a_warning() -> None:
    import inspect

    from agent_framework.core.workflow_engine import _BY_POSITION

    parameters = list(inspect.signature(WorkflowEngine.__init__).parameters)
    assert [*parameters[3:]] == [*_BY_POSITION, "limits"]  # none left out, in the old order
    limits = RunLimits(default_max_tokens=7)
    with pytest.warns(DeprecationWarning, match="schema_loader, .*: give the arguments") as seen:
        engine = WorkflowEngine(
            None, None, None, 3, 60, None, None, None, None, "m", workflows_dir="w", limits=limits
        )
    assert seen[0].filename == __file__
    assert (engine._max_parallel, engine._default_timeout_seconds) == (3, 60)
    assert (engine._default_model, engine._workflows_dir) == ("m", "w")
    assert engine._limits == limits
    with pytest.raises(TypeError, match="at most 30 arguments"):
        WorkflowEngine(*[None] * 40)


def test_a_subclass_may_pass_its_arguments_on_by_position() -> None:
    class Own(WorkflowEngine):
        def __init__(self, client: Any, loader: Any) -> None:
            super().__init__(client, loader)

    class Open(WorkflowEngine):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)

    loader = SchemaLoader()
    for engine in (Own, Open):
        with pytest.warns(DeprecationWarning, match="by name"):
            assert engine(None, loader)._schema_loader is loader
    with pytest.raises(TypeError, match="multiple values for schema_loader"):
        WorkflowEngine(None, loader, schema_loader=SchemaLoader())
