"""Tests for SchemaComparator class."""

import pytest

from agent_framework.core import SchemaComparator


class TestSchemaComparator:
    """Test suite for SchemaComparator class."""

    @pytest.fixture
    def input_schema(self):
        """Create a sample input schema."""
        return {
            "type": "object",
            "required": ["task_id", "task_description", "user_context"],
            "properties": {
                "task_id": {"type": "string"},
                "task_description": {"type": "string"},
                "user_context": {"type": "string"},
                "metadata": {
                    "type": "object",
                    "properties": {
                        "timestamp": {"type": "string"}
                    }
                }
            }
        }

    @pytest.fixture
    def output_schema(self):
        """Create a sample output schema."""
        return {
            "type": "object",
            "required": ["task_id", "analysis", "confidence"],
            "properties": {
                "task_id": {"type": "string"},
                "analysis": {"type": "string"},
                "confidence": {"type": "number", "minimum": 0, "maximum": 1},
                "metadata": {
                    "type": "object",
                    "properties": {
                        "timestamp": {"type": "number"}
                    }
                }
            }
        }

    def test_find_identical_fields(self, input_schema, output_schema):
        """Test finding fields that exist in both schemas."""
        identical = SchemaComparator.find_identical_fields(
            input_schema,
            output_schema
        )

        assert "task_id" in identical
        assert "metadata" in identical
        assert "metadata.timestamp" in identical

        # These should not be in identical
        assert "task_description" not in identical
        assert "analysis" not in identical

    def test_find_derived_fields(self, input_schema, output_schema):
        """Test finding fields that need to be derived."""
        derived = SchemaComparator.find_derived_fields(
            input_schema,
            output_schema
        )

        assert "analysis" in derived
        assert derived["analysis"]["type"] == "string"

        assert "confidence" in derived
        assert derived["confidence"]["type"] == "number"
        assert derived["confidence"]["minimum"] == 0
        assert derived["confidence"]["maximum"] == 1

        # These should not be in derived (they're in input)
        assert "task_id" not in derived
        assert "task_description" not in derived

    def test_find_field_type_changes(self, input_schema, output_schema):
        """Test finding fields where type changes."""
        type_changes = SchemaComparator.find_field_type_changes(
            input_schema,
            output_schema
        )

        # timestamp changes from string to number
        assert "metadata.timestamp" in type_changes
        assert type_changes["metadata.timestamp"] == ("string", "number")

        # task_id stays the same
        assert "task_id" not in type_changes

    def test_get_transformation_summary(self, input_schema, output_schema):
        """Test getting comprehensive transformation summary."""
        summary = SchemaComparator.get_transformation_summary(
            input_schema,
            output_schema
        )

        # Passthrough fields (no type change)
        assert "task_id" in summary["passthrough_fields"]

        # Derived fields (only in output)
        assert "analysis" in summary["derived_fields"]
        assert "confidence" in summary["derived_fields"]

        # Type changes
        assert "metadata.timestamp" in summary["type_changes"]

        # Input only fields
        assert "task_description" in summary["input_only_fields"]
        assert "user_context" in summary["input_only_fields"]

        # Output only fields
        assert "analysis" in summary["output_only_fields"]
        assert "confidence" in summary["output_only_fields"]

    def test_compare_required_fields(self, input_schema, output_schema):
        """Test comparing required fields between schemas."""
        comparison = SchemaComparator.compare_required_fields(
            input_schema,
            output_schema
        )

        # Common required
        assert "task_id" in comparison["common_required"]

        # Only required in input
        assert "task_description" in comparison["input_required_only"]
        assert "user_context" in comparison["input_required_only"]

        # Only required in output
        assert "analysis" in comparison["output_required_only"]
        assert "confidence" in comparison["output_required_only"]


class TestSchemaComparatorEdgeCases:
    """Test edge cases and error conditions."""

    def test_identical_schemas(self):
        """Test comparing identical schemas."""
        schema = {
            "type": "object",
            "required": ["field1"],
            "properties": {
                "field1": {"type": "string"},
                "field2": {"type": "number"}
            }
        }

        identical = SchemaComparator.find_identical_fields(schema, schema)
        assert "field1" in identical
        assert "field2" in identical

        derived = SchemaComparator.find_derived_fields(schema, schema)
        assert len(derived) == 0

        type_changes = SchemaComparator.find_field_type_changes(schema, schema)
        assert len(type_changes) == 0

    def test_completely_different_schemas(self):
        """Test comparing schemas with no overlap."""
        input_schema = {
            "type": "object",
            "properties": {
                "field_a": {"type": "string"},
                "field_b": {"type": "number"}
            }
        }

        output_schema = {
            "type": "object",
            "properties": {
                "field_x": {"type": "string"},
                "field_y": {"type": "number"}
            }
        }

        identical = SchemaComparator.find_identical_fields(
            input_schema,
            output_schema
        )
        assert len(identical) == 0

        derived = SchemaComparator.find_derived_fields(
            input_schema,
            output_schema
        )
        assert "field_x" in derived
        assert "field_y" in derived

    def test_empty_schemas(self):
        """Test comparing empty schemas."""
        schema1 = {"type": "object", "properties": {}}
        schema2 = {"type": "object", "properties": {}}

        identical = SchemaComparator.find_identical_fields(schema1, schema2)
        assert len(identical) == 0

        derived = SchemaComparator.find_derived_fields(schema1, schema2)
        assert len(derived) == 0

    def test_nested_field_paths(self):
        """Test extracting deeply nested field paths."""
        schema = {
            "type": "object",
            "properties": {
                "level1": {
                    "type": "object",
                    "properties": {
                        "level2": {
                            "type": "object",
                            "properties": {
                                "level3": {
                                    "type": "string"
                                }
                            }
                        }
                    }
                }
            }
        }

        field_paths = SchemaComparator._extract_field_paths(schema)
        assert "level1" in field_paths
        assert "level1.level2" in field_paths
        assert "level1.level2.level3" in field_paths

    def test_array_items_in_comparison(self):
        """Test comparing schemas with array items."""
        input_schema = {
            "type": "object",
            "properties": {
                "tags": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "id": {"type": "string"},
                            "value": {"type": "number"}
                        }
                    }
                }
            }
        }

        output_schema = {
            "type": "object",
            "properties": {
                "tags": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "id": {"type": "string"},
                            "processed": {"type": "boolean"}
                        }
                    }
                }
            }
        }

        identical = SchemaComparator.find_identical_fields(
            input_schema,
            output_schema
        )
        assert "tags" in identical
        assert "tags.items.id" in identical

        # Note: find_derived_fields has limitations with nested array items
        # due to the ambiguity of 'items' being both a field name and schema keyword
        # For simple field-level comparisons, use get_transformation_summary

        summary = SchemaComparator.get_transformation_summary(
            input_schema,
            output_schema
        )
        assert "tags.items.value" in summary["input_only_fields"]
        assert "tags.items.processed" in summary["output_only_fields"]

    def test_get_field_schema_by_path(self):
        """Test getting field schema by path."""
        schema = {
            "type": "object",
            "properties": {
                "user": {
                    "type": "object",
                    "properties": {
                        "name": {
                            "type": "string",
                            "minLength": 1
                        }
                    }
                }
            }
        }

        field_schema = SchemaComparator._get_field_schema_by_path(
            schema,
            "user.name"
        )

        assert field_schema is not None
        assert field_schema["type"] == "string"
        assert field_schema["minLength"] == 1

    def test_get_field_schema_by_path_not_found(self):
        """Test getting non-existent field schema by path."""
        schema = {
            "type": "object",
            "properties": {
                "field": {"type": "string"}
            }
        }

        field_schema = SchemaComparator._get_field_schema_by_path(
            schema,
            "nonexistent.path"
        )

        assert field_schema is None

    def test_multiple_type_fields_in_comparison(self):
        """Test comparing fields with multiple types."""
        input_schema = {
            "type": "object",
            "properties": {
                "flexible": {
                    "type": ["string", "number"]
                }
            }
        }

        output_schema = {
            "type": "object",
            "properties": {
                "flexible": {
                    "type": "string"
                }
            }
        }

        type_changes = SchemaComparator.find_field_type_changes(
            input_schema,
            output_schema
        )

        # Should detect type change
        assert "flexible" in type_changes
        assert "string | number" in type_changes["flexible"][0]
        assert "string" == type_changes["flexible"][1]
