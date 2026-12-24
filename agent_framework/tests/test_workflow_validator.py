"""Tests for WorkflowValidator class."""

import copy
import json
import tempfile
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from agent_framework.core.schema_loader import SchemaLoader
from agent_framework.core.workflow_engine import WorkflowEngine
from agent_framework.core.workflow_exceptions import WorkflowValidationError
from agent_framework.core.workflow_validator import WorkflowValidator


class TestWorkflowValidatorSetup:
    """Test suite for WorkflowValidator setup."""

    @pytest.fixture
    def temp_schema_dir(self):
        """Create temporary schema directory with workflow schema."""

        with tempfile.TemporaryDirectory() as tmpdir:
            schema_dir = Path(tmpdir) / "schemas"

            schema_dir.mkdir()

            # Create minimal workflow schema

            workflow_schema = {
                "$schema": "http://json-schema.org/draft-07/schema#",
                "type": "object",
                "required": ["workflow_id", "workflow_name", "version", "nodes"],
                "properties": {
                    "workflow_id": {"type": "string"},
                    "workflow_name": {"type": "string"},
                    "version": {"type": "string"},
                    "execution_strategy": {
                        "type": "string",
                        "enum": ["sequential", "parallel", "dag", "single_task"],
                    },
                    "workflow_input": {"type": "object"},
                    "workflow_output": {"type": "object"},
                    "nodes": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "required": ["node_id", "node_type"],
                            "properties": {
                                "node_id": {"type": "string"},
                                "node_type": {
                                    "type": "string",
                                    "enum": [
                                        "task",
                                        "group",
                                        "aggregator",
                                        "conditional",
                                        "loop",
                                    ],
                                },
                                "dependencies": {
                                    "type": "array",
                                    "items": {"type": "string"},
                                },
                                "input_mapping": {"type": "object"},
                                "output_mapping": {"type": "object"},
                                "agent_component": {"type": "object"},
                                "aggregation_config": {"type": "object"},
                                "conditional_config": {"type": "object"},
                                "group_nodes": {
                                    "type": "array",
                                    "items": {"type": "string"},
                                },
                            },
                        },
                    },
                },
            }

            with open(schema_dir / "workflow_definition_schema.json", "w") as f:
                json.dump(workflow_schema, f)

            yield str(schema_dir)

    def test_initialization_with_loader(self, temp_schema_dir):
        """Test initialization with schema loader."""

        loader = SchemaLoader(temp_schema_dir)

        validator = WorkflowValidator(schema_loader=loader)

        assert validator._schema_loader == loader

    def test_initialization_with_directory(self, temp_schema_dir):
        """Test initialization with schema directory."""

        validator = WorkflowValidator(schema_directory=temp_schema_dir)

        assert validator._schema_loader is not None


class TestWorkflowValidatorSchema:
    """Test suite for schema validation."""

    @pytest.fixture
    def validator(self, temp_schema_dir):
        """Create validator with temp schemas."""

        loader = SchemaLoader(temp_schema_dir)

        return WorkflowValidator(schema_loader=loader)

    @pytest.fixture
    def temp_schema_dir(self):
        """Create temporary schema directory."""

        with tempfile.TemporaryDirectory() as tmpdir:
            schema_dir = Path(tmpdir) / "schemas"

            schema_dir.mkdir()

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
                    "nodes": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "required": ["node_id", "node_type"],
                            "properties": {
                                "node_id": {"type": "string"},
                                "node_type": {"type": "string"},
                                "dependencies": {"type": "array"},
                                "input_mapping": {"type": "object"},
                                "output_mapping": {"type": "object"},
                                "agent_component": {"type": "object"},
                                "aggregation_config": {"type": "object"},
                                "conditional_config": {"type": "object"},
                                "group_nodes": {"type": "array"},
                            },
                        },
                    },
                },
            }

            with open(schema_dir / "workflow_definition_schema.json", "w") as f:
                json.dump(workflow_schema, f)

            yield str(schema_dir)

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
                    "dependencies": [],
                    "agent_component": {
                        "input_schema": {"source_type": "inline", "inline": {}},
                        "output_schema": {"source_type": "inline", "inline": {}},
                        "system_prompt": {
                            "source_type": "inline",
                            "inline": "Process data",
                        },
                    },
                },
                {
                    "node_id": "step_2",
                    "node_type": "task",
                    "dependencies": ["step_1"],
                    "input_mapping": {"data": {"from": "step_1.output.result"}},
                    "output_mapping": {
                        "is_workflow_output": True,
                        "workflow_output_field": "result",
                    },
                    "agent_component": {
                        "input_schema": {"source_type": "inline", "inline": {}},
                        "output_schema": {"source_type": "inline", "inline": {}},
                        "system_prompt": {
                            "source_type": "inline",
                            "inline": "Analyze data",
                        },
                    },
                },
            ],
        }

    def test_validate_valid_workflow(self, validator, valid_workflow):
        """Test validating a valid workflow."""

        is_valid, errors = validator.validate(valid_workflow)

        assert is_valid

        assert errors == []

    def test_validate_missing_required(self, validator):
        """Test validation fails for missing required fields."""

        invalid_workflow = {
            "workflow_id": "test"
            # Missing workflow_name, version, nodes
        }

        is_valid, errors = validator.validate_schema(invalid_workflow)

        assert not is_valid

        assert len(errors) > 0

    def test_validate_and_raise(self, validator):
        """Test validate_and_raise raises exception."""

        invalid_workflow = {"workflow_id": "test"}

        with pytest.raises(WorkflowValidationError) as exc_info:
            validator.validate_and_raise(invalid_workflow)

        assert "test" in str(exc_info.value)


class TestWorkflowValidatorNodeReferences:
    """Test suite for node reference validation."""

    @pytest.fixture
    def validator(self, temp_schema_dir):
        """Create validator with temp schemas."""

        loader = SchemaLoader(temp_schema_dir)

        return WorkflowValidator(schema_loader=loader)

    @pytest.fixture
    def temp_schema_dir(self):
        """Create temporary schema directory."""

        with tempfile.TemporaryDirectory() as tmpdir:
            schema_dir = Path(tmpdir) / "schemas"

            schema_dir.mkdir()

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

            yield str(schema_dir)

    def test_validate_valid_dependencies(self, validator):
        """Test validation passes for valid dependencies."""

        workflow = {
            "workflow_id": "test",
            "workflow_name": "Test",
            "version": "1.0.0",
            "nodes": [
                {"node_id": "step_1", "node_type": "task", "dependencies": []},
                {"node_id": "step_2", "node_type": "task", "dependencies": ["step_1"]},
            ],
        }

        is_valid, errors = validator.validate_node_references(workflow)

        assert is_valid

        assert errors == []

    def test_validate_invalid_dependency(self, validator):
        """Test validation fails for invalid dependency reference."""

        workflow = {
            "workflow_id": "test",
            "workflow_name": "Test",
            "version": "1.0.0",
            "nodes": [
                {"node_id": "step_1", "node_type": "task", "dependencies": []},
                {
                    "node_id": "step_2",
                    "node_type": "task",
                    "dependencies": ["nonexistent"],
                },
            ],
        }

        is_valid, errors = validator.validate_node_references(workflow)

        assert not is_valid

        assert any("nonexistent" in e for e in errors)

    def test_validate_invalid_consumed_by(self, validator):
        """Test validation fails for invalid consumed_by reference."""

        workflow = {
            "workflow_id": "test",
            "workflow_name": "Test",
            "version": "1.0.0",
            "nodes": [
                {
                    "node_id": "step_1",
                    "node_type": "task",
                    "output_mapping": {"consumed_by": ["nonexistent"]},
                }
            ],
        }

        is_valid, errors = validator.validate_node_references(workflow)

        assert not is_valid

        assert any("nonexistent" in e for e in errors)

    def test_validate_invalid_group_nodes(self, validator):
        """Test validation fails for invalid group node reference."""

        workflow = {
            "workflow_id": "test",
            "workflow_name": "Test",
            "version": "1.0.0",
            "nodes": [
                {
                    "node_id": "group_1",
                    "node_type": "group",
                    "group_nodes": ["step_1", "nonexistent"],
                },
                {"node_id": "step_1", "node_type": "task"},
            ],
        }

        is_valid, errors = validator.validate_node_references(workflow)

        assert not is_valid

        assert any("nonexistent" in e for e in errors)

    def test_validate_invalid_conditional_branch(self, validator):
        """Test validation fails for invalid conditional branch."""

        workflow = {
            "workflow_id": "test",
            "workflow_name": "Test",
            "version": "1.0.0",
            "nodes": [
                {
                    "node_id": "cond_1",
                    "node_type": "conditional",
                    "conditional_config": {
                        "condition": "true",
                        "if_true": "nonexistent_true",
                        "if_false": "nonexistent_false",
                    },
                }
            ],
        }

        is_valid, errors = validator.validate_node_references(workflow)

        assert not is_valid

        assert len(errors) == 2  # Both branches are invalid


class TestWorkflowValidatorCycles:
    """Test suite for cycle detection validation."""

    @pytest.fixture
    def validator(self, temp_schema_dir):
        """Create validator with temp schemas."""

        loader = SchemaLoader(temp_schema_dir)

        return WorkflowValidator(schema_loader=loader)

    @pytest.fixture
    def temp_schema_dir(self):
        """Create temporary schema directory."""

        with tempfile.TemporaryDirectory() as tmpdir:
            schema_dir = Path(tmpdir) / "schemas"

            schema_dir.mkdir()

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

            yield str(schema_dir)

    def test_validate_no_cycle(self, validator):
        """Test validation passes for acyclic graph."""

        workflow = {
            "workflow_id": "test",
            "workflow_name": "Test",
            "version": "1.0.0",
            "nodes": [
                {"node_id": "a", "node_type": "task", "dependencies": []},
                {"node_id": "b", "node_type": "task", "dependencies": ["a"]},
                {"node_id": "c", "node_type": "task", "dependencies": ["a", "b"]},
            ],
        }

        is_valid, errors = validator.validate_no_cycles(workflow)

        assert is_valid

        assert errors == []

    def test_validate_cycle_detected(self, validator):
        """Test validation fails for cyclic graph."""

        workflow = {
            "workflow_id": "test",
            "workflow_name": "Test",
            "version": "1.0.0",
            "nodes": [
                {"node_id": "a", "node_type": "task", "dependencies": ["c"]},
                {"node_id": "b", "node_type": "task", "dependencies": ["a"]},
                {"node_id": "c", "node_type": "task", "dependencies": ["b"]},
            ],
        }

        is_valid, errors = validator.validate_no_cycles(workflow)

        assert not is_valid

        assert any("Circular dependency" in e for e in errors)


class TestWorkflowValidatorDataFlow:
    """Test suite for data flow validation."""

    @pytest.fixture
    def validator(self, temp_schema_dir):
        """Create validator with temp schemas."""

        loader = SchemaLoader(temp_schema_dir)

        return WorkflowValidator(schema_loader=loader)

    @pytest.fixture
    def temp_schema_dir(self):
        """Create temporary schema directory."""

        with tempfile.TemporaryDirectory() as tmpdir:
            schema_dir = Path(tmpdir) / "schemas"

            schema_dir.mkdir()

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

            yield str(schema_dir)

    def test_validate_valid_data_flow(self, validator):
        """Test validation passes for valid data flow."""

        workflow = {
            "workflow_id": "test",
            "workflow_name": "Test",
            "version": "1.0.0",
            "nodes": [
                {"node_id": "step_1", "node_type": "task", "dependencies": []},
                {
                    "node_id": "step_2",
                    "node_type": "task",
                    "dependencies": ["step_1"],
                    "input_mapping": {"data": {"from": "step_1.output.result"}},
                },
            ],
        }

        is_valid, errors = validator.validate_data_flow(workflow)

        assert is_valid

        assert errors == []

    def test_validate_workflow_input_source(self, validator):
        """Test validation passes for workflow_input source."""

        workflow = {
            "workflow_id": "test",
            "workflow_name": "Test",
            "version": "1.0.0",
            "nodes": [
                {
                    "node_id": "step_1",
                    "node_type": "task",
                    "dependencies": [],
                    "input_mapping": {"data": {"from": "workflow_input.data"}},
                }
            ],
        }

        is_valid, errors = validator.validate_data_flow(workflow)

        assert is_valid

    def test_validate_nonexistent_source_node(self, validator):
        """Test validation fails for non-existent source node."""

        workflow = {
            "workflow_id": "test",
            "workflow_name": "Test",
            "version": "1.0.0",
            "nodes": [
                {
                    "node_id": "step_1",
                    "node_type": "task",
                    "dependencies": [],
                    "input_mapping": {"data": {"from": "nonexistent.output.result"}},
                }
            ],
        }

        is_valid, errors = validator.validate_data_flow(workflow)

        assert not is_valid

        assert any("nonexistent" in e for e in errors)

    def test_validate_missing_dependency(self, validator):
        """Test validation fails when source node not in dependencies."""

        workflow = {
            "workflow_id": "test",
            "workflow_name": "Test",
            "version": "1.0.0",
            "nodes": [
                {"node_id": "step_1", "node_type": "task", "dependencies": []},
                {
                    "node_id": "step_2",
                    "node_type": "task",
                    "dependencies": [],  # step_1 not listed
                    "input_mapping": {"data": {"from": "step_1.output.result"}},
                },
            ],
        }

        is_valid, errors = validator.validate_data_flow(workflow)

        assert not is_valid

        assert any("not listed as a dependency" in e for e in errors)


class TestWorkflowValidatorAggregation:
    """Test suite for aggregation source validation."""

    @pytest.fixture
    def validator(self, temp_schema_dir):
        """Create validator with temp schemas."""

        loader = SchemaLoader(temp_schema_dir)

        return WorkflowValidator(schema_loader=loader)

    @pytest.fixture
    def temp_schema_dir(self):
        """Create temporary schema directory."""

        with tempfile.TemporaryDirectory() as tmpdir:
            schema_dir = Path(tmpdir) / "schemas"

            schema_dir.mkdir()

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

            yield str(schema_dir)

    def test_validate_valid_aggregator(self, validator):
        """Test validation passes for valid aggregator."""

        workflow = {
            "workflow_id": "test",
            "workflow_name": "Test",
            "version": "1.0.0",
            "nodes": [
                {"node_id": "step_1", "node_type": "task"},
                {"node_id": "step_2", "node_type": "task"},
                {
                    "node_id": "aggregator_1",
                    "node_type": "aggregator",
                    "dependencies": ["step_1", "step_2"],
                    "aggregation_config": {
                        "strategy": "merge",
                        "source_nodes": ["step_1", "step_2"],
                    },
                },
            ],
        }

        is_valid, errors = validator.validate_aggregation_sources(workflow)

        assert is_valid

    def test_validate_aggregator_invalid_source(self, validator):
        """Test validation fails for invalid aggregator source."""

        workflow = {
            "workflow_id": "test",
            "workflow_name": "Test",
            "version": "1.0.0",
            "nodes": [
                {"node_id": "step_1", "node_type": "task"},
                {
                    "node_id": "aggregator_1",
                    "node_type": "aggregator",
                    "dependencies": ["step_1"],
                    "aggregation_config": {
                        "strategy": "merge",
                        "source_nodes": ["step_1", "nonexistent"],
                    },
                },
            ],
        }

        is_valid, errors = validator.validate_aggregation_sources(workflow)

        assert not is_valid

        assert any("nonexistent" in e for e in errors)

    def test_validate_best_score_missing_field(self, validator):
        """Test validation fails for best_score without score_field."""

        workflow = {
            "workflow_id": "test",
            "workflow_name": "Test",
            "version": "1.0.0",
            "nodes": [
                {"node_id": "step_1", "node_type": "task"},
                {
                    "node_id": "aggregator_1",
                    "node_type": "aggregator",
                    "dependencies": ["step_1"],
                    "aggregation_config": {
                        "strategy": "best_score",
                        "source_nodes": ["step_1"],
                        # Missing score_field
                    },
                },
            ],
        }

        is_valid, errors = validator.validate_aggregation_sources(workflow)

        assert not is_valid

        assert any("score_field" in e for e in errors)


class TestWorkflowValidatorSwitchNodes:
    """Test suite for switch node validation."""

    @pytest.fixture
    def validator(self, temp_schema_dir):
        """Create validator with temp schemas."""
        loader = SchemaLoader(temp_schema_dir)
        return WorkflowValidator(schema_loader=loader)

    @pytest.fixture
    def temp_schema_dir(self):
        """Create temporary schema directory."""
        with tempfile.TemporaryDirectory() as tmpdir:
            schema_dir = Path(tmpdir) / "schemas"
            schema_dir.mkdir()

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

            yield str(schema_dir)

    def test_validate_valid_switch_node(self, validator):
        """Test validation passes for valid switch node."""
        workflow = {
            "workflow_id": "test",
            "workflow_name": "Test",
            "version": "1.0.0",
            "nodes": [
                {"node_id": "rice_builder", "node_type": "task"},
                {"node_id": "create_builder", "node_type": "task"},
                {"node_id": "default_builder", "node_type": "task"},
                {
                    "node_id": "method_router",
                    "node_type": "switch",
                    "switch_config": {
                        "switch_field": "workflow_input.method",
                        "cases": {"RICE": "rice_builder", "CREATE": "create_builder"},
                        "default": "default_builder",
                    },
                },
            ],
        }

        is_valid, errors = validator.validate_switch_nodes(workflow)
        assert is_valid
        assert errors == []

    def test_validate_switch_node_missing_config(self, validator):
        """Test validation fails for switch node without switch_config."""
        workflow = {
            "workflow_id": "test",
            "workflow_name": "Test",
            "version": "1.0.0",
            "nodes": [
                {
                    "node_id": "switch1",
                    "node_type": "switch",
                    # Missing switch_config
                },
            ],
        }

        is_valid, errors = validator.validate_switch_nodes(workflow)
        assert not is_valid
        assert any("missing switch_config" in e for e in errors)

    def test_validate_switch_node_missing_switch_field(self, validator):
        """Test validation fails for switch node without switch_field."""
        workflow = {
            "workflow_id": "test",
            "workflow_name": "Test",
            "version": "1.0.0",
            "nodes": [
                {
                    "node_id": "switch1",
                    "node_type": "switch",
                    "switch_config": {
                        "cases": {"value": "handler"}
                        # Missing switch_field
                    },
                },
            ],
        }

        is_valid, errors = validator.validate_switch_nodes(workflow)
        assert not is_valid
        assert any("switch_field" in e for e in errors)

    def test_validate_switch_node_missing_cases(self, validator):
        """Test validation fails for switch node without cases."""
        workflow = {
            "workflow_id": "test",
            "workflow_name": "Test",
            "version": "1.0.0",
            "nodes": [
                {
                    "node_id": "switch1",
                    "node_type": "switch",
                    "switch_config": {
                        "switch_field": "workflow_input.method"
                        # Missing cases
                    },
                },
            ],
        }

        is_valid, errors = validator.validate_switch_nodes(workflow)
        assert not is_valid
        assert any("cases" in e for e in errors)

    def test_validate_switch_node_empty_cases_no_default(self, validator):
        """Test validation fails for switch node with empty cases and no default."""
        workflow = {
            "workflow_id": "test",
            "workflow_name": "Test",
            "version": "1.0.0",
            "nodes": [
                {
                    "node_id": "switch1",
                    "node_type": "switch",
                    "switch_config": {
                        "switch_field": "workflow_input.method",
                        "cases": {},  # Empty cases
                        # No default
                    },
                },
            ],
        }

        is_valid, errors = validator.validate_switch_nodes(workflow)
        assert not is_valid
        assert any("at least one case or a default" in e for e in errors)

    def test_validate_switch_node_empty_cases_with_default(self, validator):
        """Test validation passes for switch node with empty cases but with default."""
        workflow = {
            "workflow_id": "test",
            "workflow_name": "Test",
            "version": "1.0.0",
            "nodes": [
                {"node_id": "default_handler", "node_type": "task"},
                {
                    "node_id": "switch1",
                    "node_type": "switch",
                    "switch_config": {
                        "switch_field": "workflow_input.method",
                        "cases": {},  # Empty cases but has default
                        "default": "default_handler",
                    },
                },
            ],
        }

        is_valid, errors = validator.validate_switch_nodes(workflow)
        assert is_valid
        assert errors == []

    def test_validate_switch_node_invalid_case_reference(self, validator):
        """Test validation fails for switch node with invalid case node reference."""
        workflow = {
            "workflow_id": "test",
            "workflow_name": "Test",
            "version": "1.0.0",
            "nodes": [
                {"node_id": "rice_builder", "node_type": "task"},
                {
                    "node_id": "switch1",
                    "node_type": "switch",
                    "switch_config": {
                        "switch_field": "workflow_input.method",
                        "cases": {
                            "RICE": "rice_builder",
                            "CREATE": "nonexistent_node",  # Invalid reference
                        },
                    },
                },
            ],
        }

        is_valid, errors = validator.validate_node_references(workflow)
        assert not is_valid
        assert any("nonexistent_node" in e for e in errors)

    def test_validate_switch_node_invalid_default_reference(self, validator):
        """Test validation fails for switch node with invalid default node reference."""
        workflow = {
            "workflow_id": "test",
            "workflow_name": "Test",
            "version": "1.0.0",
            "nodes": [
                {"node_id": "rice_builder", "node_type": "task"},
                {
                    "node_id": "switch1",
                    "node_type": "switch",
                    "switch_config": {
                        "switch_field": "workflow_input.method",
                        "cases": {"RICE": "rice_builder"},
                        "default": "nonexistent_default",  # Invalid reference
                    },
                },
            ],
        }

        is_valid, errors = validator.validate_node_references(workflow)
        assert not is_valid
        assert any("nonexistent_default" in e for e in errors)

    def test_validate_switch_node_all_cases_valid(self, validator):
        """Test validation passes when all case references are valid."""
        workflow = {
            "workflow_id": "test",
            "workflow_name": "Test",
            "version": "1.0.0",
            "nodes": [
                {"node_id": "rice_builder", "node_type": "task"},
                {"node_id": "create_builder", "node_type": "task"},
                {"node_id": "cot_builder", "node_type": "task"},
                {"node_id": "few_shot_builder", "node_type": "task"},
                {"node_id": "default_builder", "node_type": "task"},
                {
                    "node_id": "method_router",
                    "node_type": "switch",
                    "switch_config": {
                        "switch_field": "$.workflow_input.recommended_method",
                        "cases": {
                            "RICE": "rice_builder",
                            "CREATE": "create_builder",
                            "Chain-of-Thought": "cot_builder",
                            "Few-Shot": "few_shot_builder",
                        },
                        "default": "default_builder",
                    },
                },
            ],
        }

        is_valid, errors = validator.validate_node_references(workflow)
        assert is_valid
        assert errors == []

        is_valid, errors = validator.validate_switch_nodes(workflow)
        assert is_valid
        assert errors == []

    def test_validate_switch_node_multiple_invalid_cases(self, validator):
        """Test validation reports all invalid case references."""
        workflow = {
            "workflow_id": "test",
            "workflow_name": "Test",
            "version": "1.0.0",
            "nodes": [
                {
                    "node_id": "switch1",
                    "node_type": "switch",
                    "switch_config": {
                        "switch_field": "workflow_input.method",
                        "cases": {
                            "RICE": "nonexistent1",
                            "CREATE": "nonexistent2",
                            "CoT": "nonexistent3",
                        },
                        "default": "nonexistent_default",
                    },
                },
            ],
        }

        is_valid, errors = validator.validate_node_references(workflow)
        assert not is_valid
        # Should report all invalid references
        assert any("nonexistent1" in e for e in errors)
        assert any("nonexistent2" in e for e in errors)
        assert any("nonexistent3" in e for e in errors)
        assert any("nonexistent_default" in e for e in errors)

    def test_validate_full_workflow_with_switch(self, validator):
        """Test full workflow validation including switch nodes."""
        workflow = {
            "workflow_id": "prompt_routing_workflow",
            "workflow_name": "Prompt Method Routing Workflow",
            "version": "1.0.0",
            "nodes": [
                {
                    "node_id": "method_recommender",
                    "node_type": "task",
                    "agent_component": {},
                    "dependencies": [],
                },
                {
                    "node_id": "rice_builder",
                    "node_type": "task",
                    "agent_component": {},
                    "dependencies": ["method_router"],
                },
                {
                    "node_id": "create_builder",
                    "node_type": "task",
                    "agent_component": {},
                    "dependencies": ["method_router"],
                },
                {
                    "node_id": "cot_builder",
                    "node_type": "task",
                    "agent_component": {},
                    "dependencies": ["method_router"],
                },
                {
                    "node_id": "default_builder",
                    "node_type": "task",
                    "agent_component": {},
                    "dependencies": ["method_router"],
                },
                {
                    "node_id": "method_router",
                    "node_type": "switch",
                    "dependencies": ["method_recommender"],
                    "switch_config": {
                        "switch_field": "method_recommender.output.recommended_method",
                        "cases": {
                            "RICE": "rice_builder",
                            "CREATE": "create_builder",
                            "Chain-of-Thought": "cot_builder",
                        },
                        "default": "default_builder",
                    },
                },
            ],
        }

        is_valid, errors = validator.validate(workflow)
        assert is_valid, f"Validation failed with errors: {errors}"


class TestWorkflowValidatorLoopContext:
    """Test suite for loop context validation."""

    @pytest.fixture
    def validator(self, temp_schema_dir):
        """Create validator with temp schemas."""
        loader = SchemaLoader(temp_schema_dir)
        return WorkflowValidator(schema_loader=loader)

    @pytest.fixture
    def temp_schema_dir(self):
        """Create temporary schema directory."""
        with tempfile.TemporaryDirectory() as tmpdir:
            schema_dir = Path(tmpdir) / "schemas"
            schema_dir.mkdir()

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

            yield str(schema_dir)

    def test_validate_loop_current_item_reference(self, validator):
        """Test validation passes when node references {loop_id}_current_item."""
        workflow = {
            "workflow_id": "test_loop",
            "workflow_name": "Test Loop Workflow",
            "version": "1.0.0",
            "nodes": [
                {
                    "node_id": "process_item",
                    "node_type": "task",
                    "dependencies": [],
                    "input_mapping": {
                        "item": {"from": "subtask_processing_current_item.output.data"}
                    },
                },
                {
                    "node_id": "subtask_processing",
                    "node_type": "loop",
                    "dependencies": [],
                    "loop_config": {
                        "condition_type": "for_each",
                        "iterate_over": "workflow_input.items",
                        "loop_body": ["process_item"],
                        "max_iterations": 10,
                    },
                },
            ],
        }

        is_valid, errors = validator.validate_data_flow(workflow)
        assert is_valid, f"Validation should pass but got errors: {errors}"
        assert errors == []

    def test_validate_loop_sibling_reference(self, validator):
        """Test validation passes when node references sibling in same loop."""
        workflow = {
            "workflow_id": "test_loop",
            "workflow_name": "Test Loop Workflow",
            "version": "1.0.0",
            "nodes": [
                {
                    "node_id": "extract_data",
                    "node_type": "task",
                    "dependencies": [],
                },
                {
                    "node_id": "transform_data",
                    "node_type": "task",
                    "dependencies": [],
                    "input_mapping": {"data": {"from": "extract_data.output.result"}},
                },
                {
                    "node_id": "data_processing",
                    "node_type": "loop",
                    "dependencies": [],
                    "loop_config": {
                        "condition_type": "for_each",
                        "iterate_over": "workflow_input.items",
                        "loop_body": ["extract_data", "transform_data"],
                        "max_iterations": 10,
                    },
                },
            ],
        }

        is_valid, errors = validator.validate_data_flow(workflow)
        assert is_valid, f"Validation should pass but got errors: {errors}"
        assert errors == []

    def test_validate_loop_current_item_and_sibling_reference(self, validator):
        """Test validation passes with both current_item and sibling references."""
        workflow = {
            "workflow_id": "test_loop",
            "workflow_name": "Test Loop Workflow",
            "version": "1.0.0",
            "nodes": [
                {
                    "node_id": "extract_subtask",
                    "node_type": "task",
                    "dependencies": [],
                    "input_mapping": {
                        "subtask": {"from": "subtask_processing_current_item.output.data"}
                    },
                },
                {
                    "node_id": "process_subtask",
                    "node_type": "task",
                    "dependencies": [],
                    "input_mapping": {
                        "extracted": {"from": "extract_subtask.output.result"},
                        "original": {"from": "subtask_processing_current_item.output.data"},
                    },
                },
                {
                    "node_id": "subtask_processing",
                    "node_type": "loop",
                    "dependencies": [],
                    "loop_config": {
                        "condition_type": "for_each",
                        "iterate_over": "workflow_input.subtasks",
                        "loop_body": ["extract_subtask", "process_subtask"],
                        "max_iterations": 20,
                    },
                },
            ],
        }

        is_valid, errors = validator.validate_data_flow(workflow)
        assert is_valid, f"Validation should pass but got errors: {errors}"
        assert errors == []

    def test_validate_node_outside_loop_cannot_reference_current_item(self, validator):
        """Test validation fails when node outside loop references current_item."""
        workflow = {
            "workflow_id": "test_loop",
            "workflow_name": "Test Loop Workflow",
            "version": "1.0.0",
            "nodes": [
                {
                    "node_id": "process_item",
                    "node_type": "task",
                    "dependencies": [],
                },
                {
                    "node_id": "subtask_processing",
                    "node_type": "loop",
                    "dependencies": [],
                    "loop_config": {
                        "condition_type": "for_each",
                        "iterate_over": "workflow_input.items",
                        "loop_body": ["process_item"],
                        "max_iterations": 10,
                    },
                },
                {
                    "node_id": "outside_node",
                    "node_type": "task",
                    "dependencies": [],
                    "input_mapping": {
                        "item": {"from": "subtask_processing_current_item.output.data"}
                    },
                },
            ],
        }

        is_valid, errors = validator.validate_data_flow(workflow)
        assert not is_valid
        assert any("subtask_processing_current_item" in e for e in errors)

    def test_validate_node_outside_loop_cannot_reference_loop_body_sibling(self, validator):
        """Test validation fails when node outside loop references loop body node without dependency."""
        workflow = {
            "workflow_id": "test_loop",
            "workflow_name": "Test Loop Workflow",
            "version": "1.0.0",
            "nodes": [
                {
                    "node_id": "process_item",
                    "node_type": "task",
                    "dependencies": [],
                },
                {
                    "node_id": "subtask_processing",
                    "node_type": "loop",
                    "dependencies": [],
                    "loop_config": {
                        "condition_type": "for_each",
                        "iterate_over": "workflow_input.items",
                        "loop_body": ["process_item"],
                        "max_iterations": 10,
                    },
                },
                {
                    "node_id": "outside_node",
                    "node_type": "task",
                    "dependencies": [],  # Not listing process_item as dependency
                    "input_mapping": {"data": {"from": "process_item.output.result"}},
                },
            ],
        }

        is_valid, errors = validator.validate_data_flow(workflow)
        assert not is_valid
        assert any("not listed as a dependency" in e for e in errors)

    def test_validate_nested_loops(self, validator):
        """Test validation with nested loops (currently not supported, but shouldn't crash)."""
        workflow = {
            "workflow_id": "test_nested_loop",
            "workflow_name": "Test Nested Loop Workflow",
            "version": "1.0.0",
            "nodes": [
                {
                    "node_id": "inner_task",
                    "node_type": "task",
                    "dependencies": [],
                    "input_mapping": {"item": {"from": "inner_loop_current_item.output.data"}},
                },
                {
                    "node_id": "inner_loop",
                    "node_type": "loop",
                    "dependencies": [],
                    "loop_config": {
                        "condition_type": "for_each",
                        "iterate_over": "outer_loop_current_item.output.items",
                        "loop_body": ["inner_task"],
                        "max_iterations": 5,
                    },
                },
                {
                    "node_id": "outer_loop",
                    "node_type": "loop",
                    "dependencies": [],
                    "loop_config": {
                        "condition_type": "for_each",
                        "iterate_over": "workflow_input.batches",
                        "loop_body": ["inner_loop"],
                        "max_iterations": 10,
                    },
                },
            ],
        }

        # This should validate without crashing
        # Inner_task references inner_loop_current_item (valid)
        is_valid, errors = validator.validate_data_flow(workflow)
        assert is_valid, f"Validation should pass but got errors: {errors}"

    def test_validate_full_workflow_with_loop(self, validator):
        """Test full workflow validation with loop nodes."""
        workflow = {
            "workflow_id": "document_processing_workflow",
            "workflow_name": "Document Processing Workflow",
            "version": "1.0.0",
            "nodes": [
                {
                    "node_id": "extract_sections",
                    "node_type": "task",
                    "agent_component": {},
                    "dependencies": [],
                },
                {
                    "node_id": "process_section",
                    "node_type": "task",
                    "agent_component": {},
                    "dependencies": [],
                    "input_mapping": {
                        "section": {"from": "section_processing_current_item.output.section_text"}
                    },
                },
                {
                    "node_id": "classify_section",
                    "node_type": "task",
                    "agent_component": {},
                    "dependencies": [],
                    "input_mapping": {
                        "processed": {"from": "process_section.output.result"},
                        "original": {"from": "section_processing_current_item.output.section_text"},
                    },
                },
                {
                    "node_id": "section_processing",
                    "node_type": "loop",
                    "dependencies": ["extract_sections"],
                    "loop_config": {
                        "condition_type": "for_each",
                        "iterate_over": "extract_sections.output.sections",
                        "loop_body": ["process_section", "classify_section"],
                        "max_iterations": 50,
                    },
                },
                {
                    "node_id": "combine_results",
                    "node_type": "aggregator",
                    "dependencies": ["section_processing"],
                    "aggregation_config": {
                        "strategy": "merge",
                        "source_nodes": ["section_processing"],
                    },
                },
            ],
        }

        is_valid, errors = validator.validate(workflow)
        assert is_valid, f"Validation failed with errors: {errors}"


class TestWorkflowValidatorSingleTask:
    """single_task workflows must have exactly one top-level node (#117)."""

    EXAMPLE = (
        Path(__file__).resolve().parent.parent
        / "workflows"
        / "templates"
        / "single_task_summary.json"
    )

    @pytest.fixture
    def validator(self):
        return WorkflowValidator()

    @staticmethod
    def _workflow(nodes):
        return {"execution_strategy": "single_task", "nodes": nodes}

    def test_single_task_with_two_top_level_nodes_fails(self, validator):
        workflow = json.loads(self.EXAMPLE.read_text(encoding="utf-8"))
        assert validator.validate(workflow) == (True, [])
        extra = copy.deepcopy(workflow["nodes"][0])
        extra["node_id"] = "second_summary"
        workflow["nodes"].append(extra)

        is_valid, errors = validator.validate(workflow)

        assert not is_valid
        assert len(errors) == 1
        assert "single_task" in errors[0]
        assert "extra: second_summary" in errors[0]

    def test_single_task_counts_only_top_level_nodes(self, validator):
        workflow = self._workflow(
            [
                {"node_id": "group", "node_type": "group", "group_nodes": ["a", "b"]},
                {"node_id": "a", "node_type": "task"},
                {"node_id": "b", "node_type": "task", "error_handling": {"fallback_node": "c"}},
                {"node_id": "c", "node_type": "task"},
            ]
        )

        assert validator.validate_single_task(workflow) == (True, [])

    def test_other_strategies_allow_several_top_level_nodes(self, validator):
        workflow = self._workflow([{"node_id": "a"}, {"node_id": "b"}])
        workflow["execution_strategy"] = "parallel"

        assert validator.validate_single_task(workflow) == (True, [])


class TestWorkflowValidatorOrchestrationHints:
    """can_fail_gracefully and critical_for_success contradict each other (#118)."""

    @pytest.fixture
    def validator(self):
        return WorkflowValidator()

    @staticmethod
    def _workflow(can_fail_gracefully, critical_for_success):
        workflow = json.loads(TestWorkflowValidatorSingleTask.EXAMPLE.read_text(encoding="utf-8"))
        workflow["nodes"][0]["orchestration_hints"] = {
            "can_fail_gracefully": can_fail_gracefully,
            "critical_for_success": critical_for_success,
            "parallel_candidate": False,
        }
        # The check runs whatever the validation flags say
        workflow["validation"] = {
            "validate_dependencies": False,
            "validate_data_flow": False,
            "validate_schemas": False,
        }
        return workflow

    def test_both_true_is_rejected(self, validator):
        workflow = self._workflow(True, True)
        node_id = workflow["nodes"][0]["node_id"]

        is_valid, errors = validator.validate(workflow)

        assert not is_valid
        assert errors == [
            f"Node '{node_id}' sets both orchestration_hints can_fail_gracefully and "
            "critical_for_success to true; a critical node cannot fail gracefully, so set "
            "at most one of them"
        ]

    @pytest.mark.parametrize("graceful, critical", [(False, False), (True, False), (False, True)])
    def test_other_combinations_are_valid(self, validator, graceful, critical):
        assert validator.validate(self._workflow(graceful, critical)) == (True, [])


class TestWorkflowValidatorNodeConfigs:
    """A node without the config its node_type runs from is refused before the run (#438)."""

    @pytest.mark.parametrize(
        "node_type, key",
        [
            ("task", "agent_component"),
            ("group", "group_nodes"),
            ("conditional", "conditional_config"),
            ("aggregator", "aggregation_config"),
            ("loop", "loop_config"),
        ],
    )
    def test_missing_config_is_refused(self, node_type, key):
        workflow = json.loads(TestWorkflowValidatorSingleTask.EXAMPLE.read_text(encoding="utf-8"))
        workflow["execution_strategy"] = "sequential"
        first = workflow["nodes"][0]["node_id"]
        workflow["nodes"].append(
            {"node_id": "the_node", "node_type": node_type, "dependencies": [first]}
        )
        expected = [f"{node_type.capitalize()} node 'the_node' is missing {key}"]
        engine = WorkflowEngine(llm_client=MagicMock(), default_model="gpt-4")

        assert engine.validate(workflow) == (False, expected)
        assert engine.preflight(workflow, {}) == expected


class TestWorkflowValidatorConfigTemplates:
    """``${...}`` templates in execution_config / selected_model (issue #115)."""

    EXAMPLE = TestWorkflowValidatorSingleTask.EXAMPLE

    @pytest.fixture
    def validator(self):
        return WorkflowValidator()

    @staticmethod
    def _task(node_id, dependencies=(), temperature=None, model=None):
        agent = {"execution_config": {}, "model_requirements": {}}
        if temperature is not None:
            agent["execution_config"]["temperature"] = temperature
        if model is not None:
            agent["model_requirements"]["selected_model"] = model
        return {
            "node_id": node_id,
            "node_type": "task",
            "dependencies": list(dependencies),
            "agent_component": agent,
        }

    def test_missing_node_fails_full_validation(self, validator):
        workflow = json.loads(self.EXAMPLE.read_text(encoding="utf-8"))
        agent = workflow["nodes"][0]["agent_component"]
        agent.setdefault("execution_config", {})["temperature"] = "${ghost.output.t}"

        is_valid, errors = validator.validate(workflow)

        assert not is_valid
        assert errors == [
            "Node 'summarize' execution_config.temperature template '${ghost.output.t}' "
            "references non-existent node 'ghost'"
        ]

    def test_existing_node_not_upstream_fails(self, validator):
        workflow = {
            "nodes": [
                self._task("recommend"),
                self._task("run", model="${recommend.output.recommendation.model_id}"),
            ]
        }

        is_valid, errors = validator.validate_config_templates(workflow)

        assert not is_valid
        assert len(errors) == 1
        assert "model_requirements.selected_model" in errors[0]
        assert "node 'recommend' which is not upstream" in errors[0]

    def test_transitive_dependency_and_workflow_input_pass(self, validator):
        workflow = {
            "nodes": [
                self._task("recommend"),
                self._task("middle", ["recommend"]),
                self._task(
                    "run",
                    ["middle"],
                    temperature="${recommend.output.t}",
                    model="${workflow_input.model}",
                ),
            ]
        }

        assert validator.validate_config_templates(workflow) == (True, [])

    def test_container_dependency_counts_as_upstream(self, validator):
        workflow = {
            "nodes": [
                self._task("recommend"),
                {
                    "node_id": "grp",
                    "node_type": "group",
                    "dependencies": ["recommend"],
                    "group_nodes": ["run"],
                },
                self._task("run", temperature="${recommend.output.t}"),
            ]
        }

        assert validator.validate_config_templates(workflow) == (True, [])

    def test_loop_context_reference_passes(self, validator):
        workflow = {
            "nodes": [
                {
                    "node_id": "lp",
                    "node_type": "loop",
                    "loop_config": {"loop_body": ["run"]},
                },
                self._task("run", temperature="${lp_current_item.output.t}"),
            ]
        }

        assert validator.validate_config_templates(workflow) == (True, [])

    def test_path_without_output_segment_fails(self, validator):
        workflow = {"nodes": [self._task("a"), self._task("b", ["a"], temperature="${a.t}")]}

        is_valid, errors = validator.validate_config_templates(workflow)

        assert not is_valid
        assert "must reference 'workflow_input' or '<node_id>.output'" in errors[0]


class TestWorkflowValidatorFlags:
    """The ``validation`` flags switch their checks off (issue #116)."""

    EXAMPLE = TestWorkflowValidatorSingleTask.EXAMPLE

    @pytest.fixture
    def validator(self):
        return WorkflowValidator()

    @classmethod
    def _workflow(cls, **flags):
        workflow = json.loads(cls.EXAMPLE.read_text(encoding="utf-8"))
        workflow["execution_strategy"] = "sequential"
        if flags:
            workflow["validation"] = flags
        return workflow

    @classmethod
    def _missing_dependency(cls, **flags):
        workflow = cls._workflow(**flags)
        workflow["nodes"][0]["dependencies"] = ["ghost"]
        return workflow

    @classmethod
    def _bad_input_source(cls, **flags):
        workflow = cls._workflow(**flags)
        workflow["nodes"][0]["input_mapping"]["text"]["from"] = "ghost.output.text"
        return workflow

    @classmethod
    def _bad_component_schema(cls, **flags):
        workflow = cls._workflow(**flags)
        workflow["nodes"][0]["agent_component"]["output_schema"]["inline"] = {"type": 5}
        return workflow

    def test_defaults_run_every_check(self, validator):
        assert validator.validate(self._workflow()) == (True, [])
        for workflow, expected in [
            (self._missing_dependency(), "dependency on non-existent node 'ghost'"),
            (self._bad_input_source(), "input mapping 'text' references non-existent node"),
            (self._bad_component_schema(), "output_schema is not a valid JSON Schema"),
        ]:
            is_valid, errors = validator.validate(workflow)
            assert not is_valid
            assert any(expected in e for e in errors), errors

    def test_explicit_true_equals_default(self, validator):
        flags = dict(validate_data_flow=True, validate_dependencies=True, validate_schemas=True)
        assert not validator.validate(self._missing_dependency(**flags))[0]

    def test_validate_dependencies_false_still_reports_references_and_cycles(self, validator):
        """execute() can't run them, so validate() says so whatever the flag (#153)."""
        workflow = self._missing_dependency(validate_dependencies=False)
        is_valid, errors = validator.validate(workflow)
        assert not is_valid
        assert any(
            "non-existent node 'ghost'" in e and "validation.validate_dependencies false" in e
            for e in errors
        ), errors
        cycle = self._workflow(validate_dependencies=False)
        cycle["nodes"][0]["dependencies"] = ["summarize"]
        is_valid, errors = validator.validate(cycle)
        assert not is_valid
        assert any("Circular dependency detected" in e for e in errors), errors
        # Other checks still run
        assert not validator.validate(self._bad_input_source(validate_dependencies=False))[0]

    def test_validate_data_flow_false_skips_inputs_and_templates(self, validator):
        workflow = self._bad_input_source(validate_data_flow=False)
        agent = workflow["nodes"][0]["agent_component"]
        agent.setdefault("execution_config", {})["temperature"] = "${ghost.output.t}"
        assert validator.validate(workflow) == (True, [])
        assert not validator.validate(self._missing_dependency(validate_data_flow=False))[0]

    def test_validate_schemas_false_skips_component_schemas_only(self, validator):
        assert validator.validate(self._bad_component_schema(validate_schemas=False)) == (
            True,
            [],
        )
        # The definition itself is still checked against the JSON Schema
        workflow = self._workflow(validate_schemas=False)
        workflow["unknown_key"] = 1
        assert not validator.validate(workflow)[0]
        assert not validator.validate(self._missing_dependency(validate_schemas=False))[0]

    def test_component_schema_source_needs_its_field(self, validator):
        workflow = self._workflow()
        workflow["nodes"][0]["agent_component"]["input_schema"] = {"source_type": "file"}

        is_valid, errors = validator.validate_component_schemas(workflow)

        assert not is_valid
        assert errors == [
            "Node 'summarize' agent_component input_schema has source_type 'file' "
            "but no 'file_path'"
        ]

    def test_execute_refuses_missing_node_and_cycle_with_flag_off(self):
        engine = WorkflowEngine(llm_client=MagicMock(), default_model="gpt-4")
        workflow = self._missing_dependency(validate_dependencies=False)
        assert engine.validate(workflow)[0] is False  # agrees with execute() (#153)

        result = engine.execute(workflow, {"text": "hello"})

        assert not result.success
        assert "dependency on non-existent node 'ghost'" in result.error
        assert "validation.validate_dependencies false" in result.error

        cycle = self._workflow(validate_dependencies=False)
        cycle["nodes"][0]["dependencies"] = ["summarize"]
        result = engine.execute(cycle, {"text": "hello"})
        assert not result.success
        assert "Circular dependency detected" in result.error


class TestRunCycles:
    """Nodes must not run each other in a cycle: containers and fallbacks (#153)."""

    @pytest.fixture
    def validator(self):
        return WorkflowValidator()

    @staticmethod
    def _task(node_id, **extra):
        from agent_framework.tests.test_status_logger import _task

        node = _task(node_id, [], **extra)
        node.pop("output_mapping")
        return node

    @staticmethod
    def _group(node_id, members):
        return {
            "node_id": node_id,
            "node_type": "group",
            "group_nodes": members,
            "group_execution": "sequential",
        }

    @staticmethod
    def _fallback(node_id):
        return {"error_handling": {"strategy": "fallback", "fallback_node": node_id}}

    def _workflow(self, nodes, **extra):
        return {
            "workflow_id": "run_cycles",
            "workflow_name": "Run Cycles",
            "version": "1.0.0",
            "execution_strategy": "dag",
            "workflow_input": {"schema": {"source_type": "inline", "inline": {"type": "object"}}},
            "workflow_output": {"schema": {"source_type": "inline", "inline": {"type": "object"}}},
            "nodes": nodes,
            **extra,
        }

    def _cases(self):
        return {
            "groups_run_each_other": self._workflow(
                [
                    self._group("group_a", ["group_b"]),
                    self._group("group_b", ["group_a"]),
                    self._task("entry_step"),
                ]
            ),
            "group_runs_itself": self._workflow(
                [self._group("group_a", ["group_a"]), self._task("entry_step")]
            ),
            "cycle_below_a_top_level_group": self._workflow(
                [
                    self._group("outer", ["group_a"]),
                    self._group("group_a", ["group_b"]),
                    self._group("group_b", ["group_a"]),
                ]
            ),
            "mutual_fallback": self._workflow(
                [
                    self._task("first_step", **self._fallback("second_step")),
                    self._task("second_step", **self._fallback("first_step")),
                ]
            ),
            "fallback_into_a_cycle": self._workflow(
                [
                    self._task("entry_step", **self._fallback("first_step")),
                    self._task("first_step", **self._fallback("second_step")),
                    self._task("second_step", **self._fallback("first_step")),
                ]
            ),
            "default_fallback_falls_back_to_itself": self._workflow(
                [self._task("entry_step"), self._task("rescue_step")],
                global_config={
                    "default_error_handling": {
                        "strategy": "fallback",
                        "fallback_node": "rescue_step",
                    }
                },
            ),
        }

    @pytest.mark.parametrize(
        "case",
        [
            "groups_run_each_other",
            "group_runs_itself",
            "cycle_below_a_top_level_group",
            "mutual_fallback",
            "fallback_into_a_cycle",
            "default_fallback_falls_back_to_itself",
        ],
    )
    def test_run_cycle_is_rejected_and_never_executed(self, validator, case):
        workflow = self._cases()[case]

        is_valid, errors = validator.validate(workflow)

        assert not is_valid
        assert any(e.startswith("Nodes run each other in a cycle: ") for e in errors), errors
        llm = MagicMock()
        engine = WorkflowEngine(llm_client=llm, default_model="gpt-4")
        assert engine.validate(workflow)[0] is False
        result = engine.execute(workflow, {})
        assert not result.success
        assert "Nodes run each other in a cycle" in result.error
        llm.chat.completions.create.assert_not_called()

    def test_cycle_path_names_the_nodes(self, validator):
        errors = validator.validate_run_cycles(self._cases()["fallback_into_a_cycle"])[1]

        assert errors == [
            "Nodes run each other in a cycle: first_step -> second_step -> first_step "
            "(through group_nodes, loop_body, conditional/switch branches or fallback_node); "
            "it cannot execute"
        ]

    def test_default_fallback_cycle_names_the_default(self, validator):
        errors = validator.validate_run_cycles(
            self._cases()["default_fallback_falls_back_to_itself"]
        )[1]

        assert errors[0].startswith("Nodes run each other in a cycle: rescue_step -> rescue_step")

    def test_own_error_handling_breaks_the_default_fallback_cycle(self, validator):
        workflow = self._cases()["default_fallback_falls_back_to_itself"]
        workflow["nodes"][1]["error_handling"] = {"strategy": "retry"}

        assert validator.validate(workflow) == (True, [])

    def test_explicit_self_fallback_keeps_its_own_message(self, validator):
        workflow = self._workflow([self._task("broken_step", **self._fallback("broken_step"))])

        errors = validator.validate(workflow)[1]

        assert errors == ["Node 'broken_step' uses itself as fallback_node"]

    def test_fallback_chains_and_shared_children_are_fine(self, validator):
        workflow = self._workflow(
            [
                self._task("entry_step", **self._fallback("first_step")),
                self._task("first_step", **self._fallback("second_step")),
                self._task("second_step"),
                self._group("group_a", ["shared_step"]),
                self._group("group_b", ["shared_step"]),
                self._task("shared_step"),
            ]
        )

        assert validator.validate_run_cycles(workflow) == (True, [])

    def test_checked_whatever_the_validation_flags_say(self, validator):
        workflow = self._cases()["mutual_fallback"]
        workflow["validation"] = {
            "validate_dependencies": False,
            "validate_data_flow": False,
            "validate_schemas": False,
        }

        assert not validator.validate(workflow)[0]


class TestValidateAgreesWithExecute:
    """WorkflowEngine.validate() reports what execute() refuses (#153)."""

    def test_bundled_examples_stay_valid(self):
        from agent_framework.tests.test_example_workflows import ALL_WORKFLOWS, _load

        engine = WorkflowEngine(llm_client=MagicMock(), default_model="gpt-4")
        for path in ALL_WORKFLOWS:
            assert engine.validate(_load(Path(path))) == (True, []), path.name
