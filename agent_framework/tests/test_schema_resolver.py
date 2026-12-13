"""Tests for SchemaResolver class."""

import json
import tempfile
from pathlib import Path

import pytest

from agent_framework.core.prompt_loader import PromptLoader
from agent_framework.core.schema_loader import SchemaLoader
from agent_framework.core.schema_resolver import SchemaResolver
from agent_framework.core.workflow_exceptions import WorkflowSchemaResolutionError


class TestSchemaResolverSetup:
    """Test suite for SchemaResolver setup."""

    @pytest.fixture
    def temp_dirs(self):
        """Create temporary directories for schemas and prompts."""

        with tempfile.TemporaryDirectory() as tmpdir:
            schema_dir = Path(tmpdir) / "schemas"

            prompt_dir = Path(tmpdir) / "prompts"

            schema_dir.mkdir()

            prompt_dir.mkdir()

            # Create a sample schema

            schema = {"type": "object", "properties": {"name": {"type": "string"}}}

            with open(schema_dir / "sample.json", "w") as f:
                json.dump(schema, f)

            # Create common directory with definitions

            common_dir = schema_dir / "common"

            common_dir.mkdir()

            enums = {"$defs": {"status": {"type": "string", "enum": ["active", "inactive"]}}}

            with open(common_dir / "enums.json", "w") as f:
                json.dump(enums, f)

            # Create a sample prompt

            component_dir = prompt_dir / "sample_component"

            component_dir.mkdir()

            with open(component_dir / "system.md", "w") as f:
                f.write("You are a helpful assistant.")

            yield str(schema_dir), str(prompt_dir)

    def test_initialization_with_loaders(self, temp_dirs):
        """Test initialization with existing loaders."""

        schema_dir, prompt_dir = temp_dirs

        schema_loader = SchemaLoader(schema_dir)

        prompt_loader = PromptLoader(prompt_dir)

        resolver = SchemaResolver(schema_loader, prompt_loader)

        assert resolver._schema_loader == schema_loader

        assert resolver._prompt_loader == prompt_loader

    def test_initialization_with_directories(self, temp_dirs):
        """Test initialization with directory paths."""

        schema_dir, prompt_dir = temp_dirs

        resolver = SchemaResolver(schema_directory=schema_dir, prompt_directory=prompt_dir)

        assert resolver._schema_loader is not None

        assert resolver._prompt_loader is not None


class TestSchemaResolverInline:
    """Test suite for inline schema resolution."""

    @pytest.fixture
    def resolver(self, temp_dirs):
        """Create resolver with temp directories."""

        schema_dir, prompt_dir = temp_dirs

        return SchemaResolver(schema_directory=schema_dir, prompt_directory=prompt_dir)

    @pytest.fixture
    def temp_dirs(self):
        """Create temporary directories."""

        with tempfile.TemporaryDirectory() as tmpdir:
            schema_dir = Path(tmpdir) / "schemas"

            prompt_dir = Path(tmpdir) / "prompts"

            schema_dir.mkdir()

            prompt_dir.mkdir()

            yield str(schema_dir), str(prompt_dir)

    def test_resolve_inline_schema(self, resolver):
        """Test resolving inline schema."""

        schema_source = {
            "source_type": "inline",
            "inline": {"type": "object", "properties": {"name": {"type": "string"}}},
        }

        resolved = resolver.resolve_schema(schema_source)

        assert resolved["type"] == "object"

        assert "name" in resolved["properties"]

    def test_resolve_inline_schema_missing_inline(self, resolver):
        """Test error when inline field is missing."""

        schema_source = {
            "source_type": "inline"
            # Missing "inline" field
        }

        with pytest.raises(WorkflowSchemaResolutionError) as exc_info:
            resolver.resolve_schema(schema_source)

        assert "inline" in str(exc_info.value).lower()

    def test_resolve_inline_prompt(self, resolver):
        """Test resolving inline prompt."""

        prompt_source = {"source_type": "inline", "inline": "You are a data analyst."}

        resolved = resolver.resolve_prompt(prompt_source)

        assert resolved == "You are a data analyst."

    def test_resolve_inline_prompt_missing_inline(self, resolver):
        """Test error when inline prompt is missing."""

        prompt_source = {"source_type": "inline"}

        with pytest.raises(WorkflowSchemaResolutionError):
            resolver.resolve_prompt(prompt_source)


class TestSchemaResolverFile:
    """Test suite for file-based schema resolution."""

    @pytest.fixture
    def temp_dirs(self):
        """Create temporary directories with sample files."""

        with tempfile.TemporaryDirectory() as tmpdir:
            schema_dir = Path(tmpdir) / "schemas"

            prompt_dir = Path(tmpdir) / "prompts"

            schema_dir.mkdir()

            prompt_dir.mkdir()

            # Create sample schema

            schema = {
                "type": "object",
                "required": ["id"],
                "properties": {"id": {"type": "string"}},
            }

            with open(schema_dir / "sample_schema.json", "w") as f:
                json.dump(schema, f)

            # Create sample prompt

            component_dir = prompt_dir / "analyzer"

            component_dir.mkdir()

            with open(component_dir / "system.md", "w") as f:
                f.write("Analyze the following data carefully.")

            with open(component_dir / "correction.md", "w") as f:
                f.write("Please fix the errors.")

            yield str(schema_dir), str(prompt_dir)

    @pytest.fixture
    def resolver(self, temp_dirs):
        """Create resolver with temp directories."""

        schema_dir, prompt_dir = temp_dirs

        return SchemaResolver(schema_directory=schema_dir, prompt_directory=prompt_dir)

    def test_resolve_file_schema(self, resolver):
        """Test resolving schema from file."""

        schema_source = {"source_type": "file", "file_path": "sample_schema.json"}

        resolved = resolver.resolve_schema(schema_source)

        assert resolved["type"] == "object"

        assert "id" in resolved["properties"]

    def test_resolve_file_schema_without_extension(self, resolver):
        """Test resolving schema without .json extension."""

        schema_source = {"source_type": "file", "file_path": "sample_schema"}

        resolved = resolver.resolve_schema(schema_source)

        assert resolved["type"] == "object"

    def test_resolve_file_schema_missing_path(self, resolver):
        """Test error when file_path is missing."""

        schema_source = {"source_type": "file"}

        with pytest.raises(WorkflowSchemaResolutionError):
            resolver.resolve_schema(schema_source)

    def test_resolve_file_schema_not_found(self, resolver):
        """Test error when schema file not found."""

        schema_source = {"source_type": "file", "file_path": "nonexistent_schema.json"}

        with pytest.raises(WorkflowSchemaResolutionError):
            resolver.resolve_schema(schema_source)


class TestSchemaResolverReference:
    """Test suite for reference-based schema resolution."""

    @pytest.fixture
    def temp_dirs(self):
        """Create temporary directories with schema references."""

        with tempfile.TemporaryDirectory() as tmpdir:
            schema_dir = Path(tmpdir) / "schemas"

            schema_dir.mkdir()

            # Create common directory

            common_dir = schema_dir / "common"

            common_dir.mkdir()

            # Create enums schema with definitions

            enums = {
                "$defs": {
                    "status": {
                        "type": "string",
                        "enum": ["pending", "active", "completed"],
                    },
                    "priority": {"type": "string", "enum": ["low", "medium", "high"]},
                }
            }

            with open(common_dir / "enums.json", "w") as f:
                json.dump(enums, f)

            # Create a full schema

            full_schema = {"type": "object", "properties": {"name": {"type": "string"}}}

            with open(schema_dir / "full_schema.json", "w") as f:
                json.dump(full_schema, f)

            yield str(schema_dir), str(tmpdir) + "/prompts"

    @pytest.fixture
    def resolver(self, temp_dirs):
        """Create resolver with temp directories."""

        schema_dir, prompt_dir = temp_dirs

        Path(prompt_dir).mkdir(exist_ok=True)

        return SchemaResolver(schema_directory=schema_dir, prompt_directory=prompt_dir)

    def test_resolve_reference_full_schema(self, resolver):
        """Test resolving reference to full schema."""

        schema_source = {"source_type": "reference", "reference": "full_schema"}

        resolved = resolver.resolve_schema(schema_source)

        assert resolved["type"] == "object"

        assert "name" in resolved["properties"]

    def test_resolve_reference_with_pointer(self, resolver):
        """Test resolving reference with JSON pointer."""

        schema_source = {
            "source_type": "reference",
            "reference": "common/enums#/$defs/status",
        }

        resolved = resolver.resolve_schema(schema_source)

        assert resolved["type"] == "string"

        assert "pending" in resolved["enum"]

    def test_resolve_reference_missing_pointer(self, resolver):
        """Test error for invalid pointer."""

        schema_source = {
            "source_type": "reference",
            "reference": "common/enums#/$defs/nonexistent",
        }

        with pytest.raises(WorkflowSchemaResolutionError):
            resolver.resolve_schema(schema_source)

    def test_resolve_reference_missing_reference_field(self, resolver):
        """Test error when reference field is missing."""

        schema_source = {"source_type": "reference"}

        with pytest.raises(WorkflowSchemaResolutionError):
            resolver.resolve_schema(schema_source)


class TestSchemaResolverPromptComponent:
    """Test suite for component-based prompt resolution."""

    @pytest.fixture
    def temp_dirs(self):
        """Create temporary directories with prompts."""

        with tempfile.TemporaryDirectory() as tmpdir:
            schema_dir = Path(tmpdir) / "schemas"

            prompt_dir = Path(tmpdir) / "prompts"

            schema_dir.mkdir()

            prompt_dir.mkdir()

            # Create task_decomposer prompts

            td_dir = prompt_dir / "task_decomposer"

            td_dir.mkdir()

            with open(td_dir / "system.md", "w") as f:
                f.write("Decompose the task into subtasks.")

            with open(td_dir / "correction.md", "w") as f:
                f.write("Please correct the decomposition.")

            yield str(schema_dir), str(prompt_dir)

    @pytest.fixture
    def resolver(self, temp_dirs):
        """Create resolver with temp directories."""

        schema_dir, prompt_dir = temp_dirs

        return SchemaResolver(schema_directory=schema_dir, prompt_directory=prompt_dir)

    def test_resolve_component_prompt_system(self, resolver):
        """Test resolving component system prompt."""

        prompt_source = {
            "source_type": "component",
            "component_name": "task_decomposer",
        }

        resolved = resolver.resolve_prompt(prompt_source)

        assert "Decompose" in resolved

    def test_resolve_component_prompt_schema_field(self, resolver):
        """The workflow schema names the field 'component'; it must resolve too."""

        prompt_source = {"source_type": "component", "component": "task_decomposer"}

        resolved = resolver.resolve_prompt(prompt_source)

        assert "Decompose" in resolved

    def test_resolve_component_prompt_correction(self, resolver):
        """Test resolving component correction prompt."""

        prompt_source = {
            "source_type": "component",
            "component_name": "task_decomposer",
            "prompt_type": "correction",
        }

        resolved = resolver.resolve_prompt(prompt_source)

        assert "correct" in resolved

    def test_resolve_component_missing_name(self, resolver):
        """Test error when component_name is missing."""

        prompt_source = {"source_type": "component"}

        with pytest.raises(WorkflowSchemaResolutionError):
            resolver.resolve_prompt(prompt_source)


class TestSchemaResolverAgentComponent:
    """Test suite for resolving complete agent_component configurations."""

    @pytest.fixture
    def temp_dirs(self):
        """Create temporary directories with full configuration."""

        with tempfile.TemporaryDirectory() as tmpdir:
            schema_dir = Path(tmpdir) / "schemas"

            prompt_dir = Path(tmpdir) / "prompts"

            schema_dir.mkdir()

            prompt_dir.mkdir()

            # Create input schema

            input_schema = {
                "type": "object",
                "required": ["text"],
                "properties": {"text": {"type": "string"}},
            }

            with open(schema_dir / "analyzer_input.json", "w") as f:
                json.dump(input_schema, f)

            # Create output schema

            output_schema = {
                "type": "object",
                "required": ["result"],
                "properties": {"result": {"type": "object"}},
            }

            with open(schema_dir / "analyzer_output.json", "w") as f:
                json.dump(output_schema, f)

            # Create prompts

            analyzer_dir = prompt_dir / "analyzer"

            analyzer_dir.mkdir()

            with open(analyzer_dir / "system.md", "w") as f:
                f.write("Analyze the input text.")

            with open(analyzer_dir / "correction.md", "w") as f:
                f.write("Fix any errors in your analysis.")

            yield str(schema_dir), str(prompt_dir)

    @pytest.fixture
    def resolver(self, temp_dirs):
        """Create resolver with temp directories."""

        schema_dir, prompt_dir = temp_dirs

        return SchemaResolver(schema_directory=schema_dir, prompt_directory=prompt_dir)

    def test_resolve_full_agent_component(self, resolver):
        """Test resolving complete agent_component configuration."""

        agent_config = {
            "input_schema": {"source_type": "file", "file_path": "analyzer_input.json"},
            "output_schema": {
                "source_type": "file",
                "file_path": "analyzer_output.json",
            },
            "system_prompt": {"source_type": "component", "component_name": "analyzer"},
            "correction_prompt": {
                "source_type": "component",
                "component_name": "analyzer",
                "prompt_type": "correction",
            },
            "max_retries": 3,
        }

        resolved = resolver.resolve_agent_component_config(agent_config, "test_node")

        assert "text" in resolved["input_schema"]["properties"]

        assert "result" in resolved["output_schema"]["properties"]

        assert "Analyze" in resolved["system_prompt"]

        assert "Fix" in resolved["correction_prompt"]

        assert resolved["max_retries"] == 3

    def test_resolve_agent_component_inline(self, resolver):
        """Test resolving agent_component with inline schemas."""

        agent_config = {
            "input_schema": {"source_type": "inline", "inline": {"type": "object"}},
            "output_schema": {"source_type": "inline", "inline": {"type": "object"}},
            "system_prompt": {"source_type": "inline", "inline": "Process this."},
        }

        resolved = resolver.resolve_agent_component_config(agent_config)

        assert resolved["input_schema"]["type"] == "object"

        assert resolved["system_prompt"] == "Process this."


class TestSchemaResolverWorkflowSchemas:
    """Test suite for resolving workflow input/output schemas."""

    @pytest.fixture
    def temp_dirs(self):
        """Create temporary directories."""

        with tempfile.TemporaryDirectory() as tmpdir:
            schema_dir = Path(tmpdir) / "schemas"

            prompt_dir = Path(tmpdir) / "prompts"

            schema_dir.mkdir()

            prompt_dir.mkdir()

            # Create workflow input schema

            input_schema = {
                "type": "object",
                "required": ["data"],
                "properties": {"data": {"type": "array"}},
            }

            with open(schema_dir / "workflow_input.json", "w") as f:
                json.dump(input_schema, f)

            yield str(schema_dir), str(prompt_dir)

    @pytest.fixture
    def resolver(self, temp_dirs):
        """Create resolver with temp directories."""

        schema_dir, prompt_dir = temp_dirs

        return SchemaResolver(schema_directory=schema_dir, prompt_directory=prompt_dir)

    def test_resolve_workflow_schemas(self, resolver):
        """Test resolving workflow input/output schemas."""

        workflow_definition = {
            "workflow_id": "test",
            "workflow_input": {
                "schema": {"source_type": "file", "file_path": "workflow_input.json"}
            },
            "workflow_output": {"schema": {"source_type": "inline", "inline": {"type": "object"}}},
        }

        resolved = resolver.resolve_workflow_schemas(workflow_definition)

        assert "data" in resolved["input_schema"]["properties"]

        assert resolved["output_schema"]["type"] == "object"

    def test_resolve_workflow_schemas_missing(self, resolver):
        """Test resolving workflow with missing schemas."""

        workflow_definition = {
            "workflow_id": "test"
            # No workflow_input or workflow_output
        }

        resolved = resolver.resolve_workflow_schemas(workflow_definition)

        assert "input_schema" not in resolved

        assert "output_schema" not in resolved


class TestSchemaResolverUnknownType:
    """Test suite for unknown source type handling."""

    @pytest.fixture
    def resolver(self):
        """Create resolver with minimal setup."""

        with tempfile.TemporaryDirectory() as tmpdir:
            schema_dir = Path(tmpdir) / "schemas"

            prompt_dir = Path(tmpdir) / "prompts"

            schema_dir.mkdir()

            prompt_dir.mkdir()

            yield SchemaResolver(schema_directory=str(schema_dir), prompt_directory=str(prompt_dir))

    def test_unknown_schema_source_type(self, resolver):
        """Test error on unknown schema source type."""

        schema_source = {"source_type": "unknown_type"}

        with pytest.raises(WorkflowSchemaResolutionError) as exc_info:
            resolver.resolve_schema(schema_source)

        assert "unknown_type" in str(exc_info.value).lower()

    def test_unknown_prompt_source_type(self, resolver):
        """Test error on unknown prompt source type."""

        prompt_source = {"source_type": "unknown_type"}

        with pytest.raises(WorkflowSchemaResolutionError) as exc_info:
            resolver.resolve_prompt(prompt_source)

        assert "unknown_type" in str(exc_info.value).lower()


class TestWorkflowFilesStayInside:
    """A workflow can't load prompt or schema files from outside their directories (#159)."""

    def test_resolver_reports_the_node(self, tmp_path: Path) -> None:
        (tmp_path / "secret").mkdir()
        (tmp_path / "secret" / "system.md").write_text("TOP SECRET")
        resolver = SchemaResolver(SchemaLoader(), PromptLoader())
        escape = "../" * 12 + str(tmp_path / "secret" / "system.md").lstrip("/")

        with pytest.raises(WorkflowSchemaResolutionError) as error:
            resolver.resolve_prompt({"source_type": "file", "file_path": escape}, node_id="leaky")

        assert "leaky" in str(error.value) and "outside the prompt directory" in str(error.value)

    def test_engine_fails_the_node_before_any_llm_call(self, tmp_path: Path) -> None:
        from unittest.mock import MagicMock

        from agent_framework.core import WorkflowEngine
        from agent_framework.tests.test_status_logger import _task

        (tmp_path / "secret").mkdir()
        (tmp_path / "secret" / "system.md").write_text("TOP SECRET")
        node = _task("leaky_step", [])
        node["agent_component"]["system_prompt"] = {
            "source_type": "file",
            "file_path": "../" * 12 + str(tmp_path / "secret" / "system.md").lstrip("/"),
        }
        workflow = {
            "workflow_id": "leaky",
            "workflow_name": "Leaky",
            "version": "1.0.0",
            "execution_strategy": "sequential",
            "workflow_input": {"schema": {"source_type": "inline", "inline": {"type": "object"}}},
            "workflow_output": {"schema": {"source_type": "inline", "inline": {"type": "object"}}},
            "nodes": [node],
        }
        llm = MagicMock()

        result = WorkflowEngine(llm_client=llm, default_model="gpt-4").execute(workflow, {})

        assert not result.success
        assert "outside the prompt directory" in result.error
        llm.chat.completions.create.assert_not_called()
        assert "TOP SECRET" not in str(result)
