"""Tests for WorkflowValidator class."""

import json

import tempfile

from pathlib import Path

import pytest

from agent_framework.core.workflow_validator import WorkflowValidator

from agent_framework.core.schema_loader import SchemaLoader

from agent_framework.core.workflow_exceptions import WorkflowValidationError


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

                        "enum": ["sequential", "parallel", "dag", "single_task"]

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

                                    "enum": ["task", "group", "aggregator", "conditional", "loop"]

                                },

                                "dependencies": {

                                    "type": "array",

                                    "items": {"type": "string"}

                                },

                                "input_mapping": {"type": "object"},

                                "output_mapping": {"type": "object"},

                                "agent_component": {"type": "object"},

                                "aggregation_config": {"type": "object"},

                                "conditional_config": {"type": "object"},

                                "group_nodes": {

                                    "type": "array",

                                    "items": {"type": "string"}

                                }

                            }

                        }

                    }

                }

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

                                "group_nodes": {"type": "array"}

                            }

                        }

                    }

                }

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

                        "system_prompt": {"source_type": "inline", "inline": "Process data"}

                    }

                },

                {

                    "node_id": "step_2",

                    "node_type": "task",

                    "dependencies": ["step_1"],

                    "input_mapping": {

                        "data": {"from": "step_1.output.result"}

                    },

                    "output_mapping": {

                        "is_workflow_output": True,

                        "workflow_output_field": "result"

                    },

                    "agent_component": {

                        "input_schema": {"source_type": "inline", "inline": {}},

                        "output_schema": {"source_type": "inline", "inline": {}},

                        "system_prompt": {"source_type": "inline", "inline": "Analyze data"}

                    }

                }

            ]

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

                    "nodes": {"type": "array"}

                }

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

                {"node_id": "step_2", "node_type": "task", "dependencies": ["step_1"]}

            ]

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

                {"node_id": "step_2", "node_type": "task", "dependencies": ["nonexistent"]}

            ]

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

                    "output_mapping": {"consumed_by": ["nonexistent"]}

                }

            ]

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

                    "group_nodes": ["step_1", "nonexistent"]

                },

                {"node_id": "step_1", "node_type": "task"}

            ]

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

                        "if_false": "nonexistent_false"

                    }

                }

            ]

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

                    "nodes": {"type": "array"}

                }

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

                {"node_id": "c", "node_type": "task", "dependencies": ["a", "b"]}

            ]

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

                {"node_id": "c", "node_type": "task", "dependencies": ["b"]}

            ]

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

                    "nodes": {"type": "array"}

                }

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

                    "input_mapping": {

                        "data": {"from": "step_1.output.result"}

                    }

                }

            ]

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

                    "input_mapping": {

                        "data": {"from": "workflow_input.data"}

                    }

                }

            ]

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

                    "input_mapping": {

                        "data": {"from": "nonexistent.output.result"}

                    }

                }

            ]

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

                    "input_mapping": {

                        "data": {"from": "step_1.output.result"}

                    }

                }

            ]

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

                    "nodes": {"type": "array"}

                }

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

                        "source_nodes": ["step_1", "step_2"]

                    }

                }

            ]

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

                        "source_nodes": ["step_1", "nonexistent"]

                    }

                }

            ]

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

                        "source_nodes": ["step_1"]

                        # Missing score_field

                    }

                }

            ]

        }

        is_valid, errors = validator.validate_aggregation_sources(workflow)

        assert not is_valid

        assert any("score_field" in e for e in errors)

