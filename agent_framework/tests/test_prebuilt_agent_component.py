"""Tests for PrebuiltLLMComponent class."""

import json
import shutil
import tempfile
from pathlib import Path
from unittest.mock import Mock

import pytest
from openai import OpenAI

from agent_framework.core import InputValidationError, OutputValidationError, PrebuiltAgentComponent
from agent_framework.core.prompt_loader import PromptLoader
from agent_framework.core.schema_loader import SchemaLoader


class TestPrebuiltLLMComponent:
    """Test suite for PrebuiltLLMComponent class."""

    @pytest.fixture
    def temp_directories(self):
        """Create temporary directories for schemas and prompts."""
        temp_dir = tempfile.mkdtemp()
        schema_dir = Path(temp_dir) / "schemas"
        prompt_dir = Path(temp_dir) / "prompts"
        schema_dir.mkdir(parents=True, exist_ok=True)
        prompt_dir.mkdir(parents=True, exist_ok=True)

        yield {"root": temp_dir, "schemas": str(schema_dir), "prompts": str(prompt_dir)}

        # Cleanup
        shutil.rmtree(temp_dir)

    @pytest.fixture
    def test_component_files(self, temp_directories):
        """Create test schema and prompt files."""
        schema_dir = Path(temp_directories["schemas"])
        prompt_dir = Path(temp_directories["prompts"])

        # Create input schema
        input_schema = {
            "$schema": "http://json-schema.org/draft-07/schema#",
            "type": "object",
            "required": ["task"],
            "properties": {"task": {"type": "string", "minLength": 1}},
        }
        with open(schema_dir / "task_decomposer_input_schema.json", "w") as f:
            json.dump(input_schema, f)

        # Create output schema
        output_schema = {
            "$schema": "http://json-schema.org/draft-07/schema#",
            "type": "object",
            "required": ["result", "confidence"],
            "properties": {
                "result": {"type": "string"},
                "confidence": {"type": "number", "minimum": 0, "maximum": 1},
            },
        }
        with open(schema_dir / "task_decomposer_output_schema.json", "w") as f:
            json.dump(output_schema, f)

        # Create system prompt
        component_prompt_dir = prompt_dir / "task_decomposer"
        component_prompt_dir.mkdir(parents=True, exist_ok=True)
        with open(component_prompt_dir / "system.md", "w") as f:
            f.write("You are a test analyzer.")

        # Create correction prompt
        with open(component_prompt_dir / "correction.md", "w") as f:
            f.write("Please correct the validation errors.")

        return temp_directories

    @pytest.fixture
    def mock_llm_client(self):
        """Create a mock LLM client."""
        client = Mock(spec=OpenAI)
        response = Mock()
        response.choices = [Mock()]
        response.choices[0].message.content = json.dumps(
            {"result": "Analysis complete", "confidence": 0.95}
        )
        response.usage.total_tokens = 100
        client.chat.completions.create.return_value = response
        return client

    def test_init_loads_all_files(self, test_component_files, mock_llm_client):
        """Test initialization loads all required files."""
        component = PrebuiltAgentComponent(
            component_name="task_decomposer",
            llm_client=mock_llm_client,
            schema_loader=SchemaLoader(test_component_files["schemas"]),
            prompt_loader=PromptLoader(test_component_files["prompts"]),
        )

        assert component.component_name == "task_decomposer"
        assert component.input_schema is not None
        assert component.output_schema is not None
        assert component.system_prompt == "You are a test analyzer."
        assert component.custom_correction_prompt == "Please correct the validation errors."

    def test_init_missing_input_schema(self, temp_directories, mock_llm_client):
        """Test initialization fails (no bundled fallback for this name, #163) if input schema is missing."""
        schema_dir = Path(temp_directories["schemas"])
        prompt_dir = Path(temp_directories["prompts"])

        # Create only output schema
        output_schema = {"type": "object", "properties": {}}
        with open(schema_dir / "custom_only_component_output_schema.json", "w") as f:
            json.dump(output_schema, f)

        # Create prompt
        component_prompt_dir = prompt_dir / "custom_only_component"
        component_prompt_dir.mkdir(parents=True, exist_ok=True)
        with open(component_prompt_dir / "system.md", "w") as f:
            f.write("Test")

        with pytest.raises(FileNotFoundError, match="Schema file not found"):
            PrebuiltAgentComponent(
                component_name="custom_only_component",
                llm_client=mock_llm_client,
                schema_loader=SchemaLoader(temp_directories["schemas"]),
                prompt_loader=PromptLoader(temp_directories["prompts"]),
            )

    def test_init_missing_output_schema(self, temp_directories, mock_llm_client):
        """Test initialization fails (no bundled fallback for this name, #163) if output schema is missing."""
        schema_dir = Path(temp_directories["schemas"])
        prompt_dir = Path(temp_directories["prompts"])

        # Create only input schema
        input_schema = {"type": "object", "properties": {}}
        with open(schema_dir / "custom_only_component_input_schema.json", "w") as f:
            json.dump(input_schema, f)

        # Create prompt
        component_prompt_dir = prompt_dir / "custom_only_component"
        component_prompt_dir.mkdir(parents=True, exist_ok=True)
        with open(component_prompt_dir / "system.md", "w") as f:
            f.write("Test")

        with pytest.raises(FileNotFoundError, match="Schema file not found"):
            PrebuiltAgentComponent(
                component_name="custom_only_component",
                llm_client=mock_llm_client,
                schema_loader=SchemaLoader(temp_directories["schemas"]),
                prompt_loader=PromptLoader(temp_directories["prompts"]),
            )

    def test_init_missing_system_prompt(self, temp_directories, mock_llm_client):
        """Test initialization fails (no bundled fallback for this name, #163) if system prompt is missing."""
        schema_dir = Path(temp_directories["schemas"])

        # Create schemas
        input_schema = {"type": "object", "properties": {}}
        output_schema = {"type": "object", "properties": {}}
        with open(schema_dir / "custom_only_component_input_schema.json", "w") as f:
            json.dump(input_schema, f)
        with open(schema_dir / "custom_only_component_output_schema.json", "w") as f:
            json.dump(output_schema, f)

        with pytest.raises(FileNotFoundError, match="Prompt file not found"):
            PrebuiltAgentComponent(
                component_name="custom_only_component",
                llm_client=mock_llm_client,
                schema_loader=SchemaLoader(temp_directories["schemas"]),
                prompt_loader=PromptLoader(temp_directories["prompts"]),
            )

    def test_init_without_correction_prompt(self, temp_directories, mock_llm_client):
        """Test initialization succeeds without correction prompt (optional)."""
        schema_dir = Path(temp_directories["schemas"])
        prompt_dir = Path(temp_directories["prompts"])

        # Create schemas
        input_schema = {
            "type": "object",
            "required": ["test"],
            "properties": {"test": {"type": "string"}},
        }
        output_schema = {
            "type": "object",
            "required": ["result"],
            "properties": {"result": {"type": "string"}},
        }
        with open(schema_dir / "model_recommender_input_schema.json", "w") as f:
            json.dump(input_schema, f)
        with open(schema_dir / "model_recommender_output_schema.json", "w") as f:
            json.dump(output_schema, f)

        # Create only system prompt (no correction prompt)
        component_prompt_dir = prompt_dir / "model_recommender"
        component_prompt_dir.mkdir(parents=True, exist_ok=True)
        with open(component_prompt_dir / "system.md", "w") as f:
            f.write("Test")

        component = PrebuiltAgentComponent(
            component_name="model_recommender",
            llm_client=mock_llm_client,
            schema_loader=SchemaLoader(temp_directories["schemas"]),
            prompt_loader=PromptLoader(temp_directories["prompts"]),
        )

        assert component.custom_correction_prompt is None

    def test_execute_with_loaded_config(self, test_component_files, mock_llm_client):
        """Test executing component with loaded configuration."""
        component = PrebuiltAgentComponent(
            component_name="task_decomposer",
            llm_client=mock_llm_client,
            llm_parameters={"model": "gpt-4"},
            schema_loader=SchemaLoader(test_component_files["schemas"]),
            prompt_loader=PromptLoader(test_component_files["prompts"]),
        )

        input_data = {"task": "Analyze data"}
        result = component.execute(input_data)

        assert result["result"] == "Analysis complete"
        assert result["confidence"] == 0.95

    def test_execute_validates_input_schema(self, test_component_files, mock_llm_client):
        """Test execution validates against loaded input schema."""
        component = PrebuiltAgentComponent(
            component_name="task_decomposer",
            llm_client=mock_llm_client,
            schema_loader=SchemaLoader(test_component_files["schemas"]),
            prompt_loader=PromptLoader(test_component_files["prompts"]),
        )

        # Invalid input (missing required 'task' field)
        input_data = {}

        with pytest.raises(InputValidationError):
            component.execute(input_data)

    def test_execute_validates_output_schema(self, test_component_files, mock_llm_client):
        """Test execution validates against loaded output schema."""
        # Configure mock to return invalid output
        mock_llm_client.chat.completions.create.return_value.choices[
            0
        ].message.content = json.dumps(
            {
                "result": "test"
                # Missing required 'confidence' field
            }
        )

        component = PrebuiltAgentComponent(
            component_name="task_decomposer",
            llm_client=mock_llm_client,
            llm_parameters={"model": "gpt-4"},
            schema_loader=SchemaLoader(test_component_files["schemas"]),
            prompt_loader=PromptLoader(test_component_files["prompts"]),
            max_retries=1,
        )

        input_data = {"task": "test"}

        with pytest.raises(OutputValidationError):
            component.execute(input_data)

    def test_custom_llm_parameters(self, test_component_files, mock_llm_client):
        """Test component uses custom LLM parameters."""
        component = PrebuiltAgentComponent(
            component_name="task_decomposer",
            llm_client=mock_llm_client,
            schema_loader=SchemaLoader(test_component_files["schemas"]),
            prompt_loader=PromptLoader(test_component_files["prompts"]),
            llm_parameters={"model": "gpt-4", "temperature": 0.5, "max_tokens": 500},
        )

        input_data = {"task": "test"}
        component.execute(input_data)

        # Verify LLM was called with custom parameters
        call_args = mock_llm_client.chat.completions.create.call_args
        assert call_args[1]["temperature"] == 0.5
        assert call_args[1]["max_tokens"] == 500

    def test_custom_max_retries(self, test_component_files, mock_llm_client):
        """Test component uses custom max_retries."""
        # Configure mock to always return invalid output
        mock_llm_client.chat.completions.create.return_value.choices[
            0
        ].message.content = json.dumps(
            {
                "result": "test"  # Missing confidence
            }
        )

        component = PrebuiltAgentComponent(
            component_name="task_decomposer",
            llm_client=mock_llm_client,
            llm_parameters={"model": "gpt-4"},
            schema_loader=SchemaLoader(test_component_files["schemas"]),
            prompt_loader=PromptLoader(test_component_files["prompts"]),
            max_retries=5,
        )

        input_data = {"task": "test"}

        with pytest.raises(OutputValidationError) as exc_info:
            component.execute(input_data)

        assert exc_info.value.attempts == 5

    def test_schema_with_refs(self, temp_directories, mock_llm_client):
        """Test component handles schemas with $ref."""
        schema_dir = Path(temp_directories["schemas"])
        prompt_dir = Path(temp_directories["prompts"])

        # Create a common definitions schema
        definitions = {
            "$schema": "http://json-schema.org/draft-07/schema#",
            "definitions": {"timestamp": {"type": "string", "format": "date-time"}},
        }
        with open(schema_dir / "common_definitions.json", "w") as f:
            json.dump(definitions, f)

        # Create input schema with $ref
        input_schema = {
            "$schema": "http://json-schema.org/draft-07/schema#",
            "type": "object",
            "required": ["task", "timestamp"],
            "properties": {
                "task": {"type": "string"},
                "timestamp": {"$ref": "common_definitions.json#/definitions/timestamp"},
            },
        }
        with open(schema_dir / "method_recommender_input_schema.json", "w") as f:
            json.dump(input_schema, f)

        # Create output schema
        output_schema = {
            "$schema": "http://json-schema.org/draft-07/schema#",
            "type": "object",
            "required": ["result"],
            "properties": {"result": {"type": "string"}},
        }
        with open(schema_dir / "method_recommender_output_schema.json", "w") as f:
            json.dump(output_schema, f)

        # Create prompt
        component_prompt_dir = prompt_dir / "method_recommender"
        component_prompt_dir.mkdir(parents=True, exist_ok=True)
        with open(component_prompt_dir / "system.md", "w") as f:
            f.write("Test")

        # Configure mock to return valid output
        mock_llm_client.chat.completions.create.return_value.choices[
            0
        ].message.content = json.dumps({"result": "success"})

        component = PrebuiltAgentComponent(
            component_name="method_recommender",
            llm_client=mock_llm_client,
            schema_loader=SchemaLoader(temp_directories["schemas"]),
            prompt_loader=PromptLoader(temp_directories["prompts"]),
        )

        # Verify schemas were loaded and resolved
        assert component.input_schema is not None
        assert component.output_schema is not None

    def test_execution_metadata(self, test_component_files, mock_llm_client):
        """Test component provides execution metadata."""
        component = PrebuiltAgentComponent(
            component_name="task_decomposer",
            llm_client=mock_llm_client,
            llm_parameters={"model": "gpt-4"},
            schema_loader=SchemaLoader(test_component_files["schemas"]),
            prompt_loader=PromptLoader(test_component_files["prompts"]),
        )

        input_data = {"task": "test"}
        result = component.execute(input_data)

        metadata = component.get_execution_metadata()
        assert metadata.attempts == 1
        assert metadata.confidence == 1.0
        assert metadata.input_valid is True
        assert metadata.output_valid is True
        assert metadata.total_tokens >= 0
        assert metadata.execution_time_ms >= 0

    def test_different_component_names(self, temp_directories, mock_llm_client):
        """Test loading different components from same directories."""
        schema_dir = Path(temp_directories["schemas"])
        prompt_dir = Path(temp_directories["prompts"])

        # Create first component
        for name in ["data_contract_designer", "workflow_assembler"]:
            input_schema = {
                "type": "object",
                "required": ["input"],
                "properties": {"input": {"type": "string"}},
            }
            output_schema = {
                "type": "object",
                "required": ["output"],
                "properties": {"output": {"type": "string"}},
            }
            with open(schema_dir / f"{name}_input_schema.json", "w") as f:
                json.dump(input_schema, f)
            with open(schema_dir / f"{name}_output_schema.json", "w") as f:
                json.dump(output_schema, f)

            component_prompt_dir = prompt_dir / name
            component_prompt_dir.mkdir(parents=True, exist_ok=True)
            with open(component_prompt_dir / "system.md", "w") as f:
                f.write(f"System prompt for {name}")

        # Configure mock
        mock_llm_client.chat.completions.create.return_value.choices[
            0
        ].message.content = json.dumps({"output": "result"})

        # Create components
        component_a = PrebuiltAgentComponent(
            component_name="data_contract_designer",
            llm_client=mock_llm_client,
            schema_loader=SchemaLoader(temp_directories["schemas"]),
            prompt_loader=PromptLoader(temp_directories["prompts"]),
        )

        component_b = PrebuiltAgentComponent(
            component_name="workflow_assembler",
            llm_client=mock_llm_client,
            schema_loader=SchemaLoader(temp_directories["schemas"]),
            prompt_loader=PromptLoader(temp_directories["prompts"]),
        )

        assert component_a.component_name == "data_contract_designer"
        assert component_b.component_name == "workflow_assembler"
        assert component_a.system_prompt == "System prompt for data_contract_designer"
        assert component_b.system_prompt == "System prompt for workflow_assembler"

    def test_custom_loaders_accept_non_bundled_component_name(
        self, temp_directories, mock_llm_client
    ):
        """Any component name works when both loaders are passed."""
        schema_dir = Path(temp_directories["schemas"])
        prompt_dir = Path(temp_directories["prompts"]) / "my_custom_component"
        prompt_dir.mkdir(parents=True)
        for kind in ("input", "output"):
            with open(schema_dir / f"my_custom_component_{kind}_schema.json", "w") as f:
                json.dump({"type": "object"}, f)
        (prompt_dir / "system.md").write_text("Custom system prompt")

        component = PrebuiltAgentComponent(
            component_name="my_custom_component",
            llm_client=mock_llm_client,
            schema_loader=SchemaLoader(temp_directories["schemas"]),
            prompt_loader=PromptLoader(temp_directories["prompts"]),
        )

        assert component.component_name == "my_custom_component"
        assert component.system_prompt == "Custom system prompt"

    @pytest.mark.parametrize("custom_loader", [None, "schema", "prompt"])
    def test_default_loaders_reject_unknown_component_name(
        self, temp_directories, mock_llm_client, custom_loader
    ):
        """With a default loader, the name must be a bundled component."""
        with pytest.raises(AssertionError, match="Invalid component_name"):
            PrebuiltAgentComponent(
                component_name="my_custom_component",
                llm_client=mock_llm_client,
                schema_loader=(
                    SchemaLoader(temp_directories["schemas"]) if custom_loader == "schema" else None
                ),
                prompt_loader=(
                    PromptLoader(temp_directories["prompts"]) if custom_loader == "prompt" else None
                ),
            )

    def test_inheritance_from_llm_component(self, test_component_files, mock_llm_client):
        """Test PrebuiltLLMComponent inherits from LLMComponent."""
        from agent_framework.core import AgentComponent

        component = PrebuiltAgentComponent(
            component_name="task_decomposer",
            llm_client=mock_llm_client,
            schema_loader=SchemaLoader(test_component_files["schemas"]),
            prompt_loader=PromptLoader(test_component_files["prompts"]),
        )

        assert isinstance(component, AgentComponent)

    def test_uses_parent_execute_method(self, test_component_files, mock_llm_client):
        """Test PrebuiltLLMComponent uses parent's execute method."""
        component = PrebuiltAgentComponent(
            component_name="task_decomposer",
            llm_client=mock_llm_client,
            llm_parameters={"model": "gpt-4"},
            schema_loader=SchemaLoader(test_component_files["schemas"]),
            prompt_loader=PromptLoader(test_component_files["prompts"]),
        )

        input_data = {"task": "test"}
        result = component.execute(input_data)

        # Verify it works like LLMComponent
        assert "result" in result
        assert "confidence" in result

        # Verify metadata is available
        metadata = component.get_execution_metadata()
        assert metadata.attempts >= 1
