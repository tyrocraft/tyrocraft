"""Tests for SchemaGuidance class."""

import pytest

from agent_framework.core.schema_guidance import SchemaGuidance


class TestSchemaGuidance:
    """Test suite for SchemaGuidance class."""

    @pytest.fixture
    def simple_schema(self):
        """Create a simple test schema with basic constraints."""
        return {
            "$schema": "http://json-schema.org/draft-07/schema#",
            "type": "object",
            "required": ["priority", "subtask_id"],
            "properties": {
                "priority": {
                    "type": "string",
                    "enum": ["low", "medium", "high", "critical"],
                    "description": "Priority level for execution"
                },
                "estimated_complexity": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 10,
                    "description": "Estimated complexity level"
                },
                "execution_description": {
                    "type": "string",
                    "minLength": 2,
                    "maxLength": 1000,
                    "description": "Detailed description of the execution"
                },
                "subtask_id": {
                    "type": "string",
                    "pattern": "^ST[0-9]{3}$",
                    "description": "Unique identifier following pattern: ST###"
                }
            }
        }

    @pytest.fixture
    def nested_schema(self):
        """Create a nested schema to test full path generation."""
        return {
            "type": "object",
            "required": ["subtask"],
            "properties": {
                "subtask": {
                    "type": "object",
                    "required": ["priority", "metadata"],
                    "properties": {
                        "priority": {
                            "type": "string",
                            "enum": ["low", "medium", "high", "critical"],
                            "description": "Detailed description of what should be accomplished"
                        },
                        "execution_description": {
                            "type": "string",
                            "minLength": 2,
                            "maxLength": 1000,
                            "description": "Detailed description of the execution"
                        },
                        "metadata": {
                            "type": "object",
                            "required": ["subtask_id"],
                            "properties": {
                                "subtask_id": {
                                    "type": "string",
                                    "pattern": "^ST[0-9]{3}$",
                                    "description": "Unique identifier following pattern: task_N or subtask_N"
                                }
                            }
                        },
                        "additional_properties": {
                            "type": "object",
                            "properties": {
                                "estimated_complexity": {
                                    "type": "integer",
                                    "minimum": 1,
                                    "maximum": 10,
                                    "description": "Estimated complexity level"
                                }
                            }
                        }
                    }
                }
            }
        }

    @pytest.fixture
    def complex_constraints_schema(self):
        """Create schema with various constraint types."""
        return {
            "type": "object",
            "properties": {
                "enum_field": {
                    "type": "string",
                    "enum": ["option1", "option2", "option3"]
                },
                "min_only": {
                    "type": "number",
                    "minimum": 5
                },
                "max_only": {
                    "type": "number",
                    "maximum": 100
                },
                "range_field": {
                    "type": "number",
                    "minimum": 10,
                    "maximum": 50
                },
                "min_length_only": {
                    "type": "string",
                    "minLength": 3
                },
                "max_length_only": {
                    "type": "string",
                    "maxLength": 20
                },
                "length_range": {
                    "type": "string",
                    "minLength": 5,
                    "maxLength": 15
                },
                "pattern_field": {
                    "type": "string",
                    "pattern": "^[A-Z]{2}[0-9]{4}$"
                },
                "format_field": {
                    "type": "string",
                    "format": "email"
                },
                "array_field": {
                    "type": "array",
                    "minItems": 2,
                    "maxItems": 5,
                    "uniqueItems": True,
                    "items": {"type": "string"}
                },
                "exclusive_min": {
                    "type": "number",
                    "exclusiveMinimum": 0
                },
                "exclusive_max": {
                    "type": "number",
                    "exclusiveMaximum": 100
                }
            }
        }

    @pytest.fixture
    def empty_schema(self):
        """Create an empty schema with no properties."""
        return {
            "type": "object",
            "properties": {}
        }

    @pytest.fixture
    def no_constraints_schema(self):
        """Create schema with properties but no constraints."""
        return {
            "type": "object",
            "properties": {
                "name": {"type": "string"},
                "age": {"type": "number"},
                "active": {"type": "boolean"}
            }
        }

    def test_initialization(self, simple_schema):
        """Test SchemaGuidance initialization."""
        guidance = SchemaGuidance(simple_schema)
        assert guidance.schema == simple_schema
        assert guidance.validator is not None

    def test_simple_guide_enum(self, simple_schema):
        """Test simple guide generation with enum constraint."""
        guidance = SchemaGuidance(simple_schema)
        result = guidance.generate_simple_guide()

        assert "priority" in result
        assert "must be one of ['low', 'medium', 'high', 'critical']" in result

    def test_simple_guide_pattern(self, simple_schema):
        """Test simple guide generation with pattern constraint."""
        guidance = SchemaGuidance(simple_schema)
        result = guidance.generate_simple_guide()

        assert "subtask_id" in result
        assert "must match pattern ^ST[0-9]{3}$" in result

    def test_simple_guide_range(self, simple_schema):
        """Test simple guide generation with numeric range."""
        guidance = SchemaGuidance(simple_schema)
        result = guidance.generate_simple_guide()

        assert "estimated_complexity" in result
        assert "must be between 1 and 10" in result

    def test_simple_guide_length(self, simple_schema):
        """Test simple guide generation with length constraint."""
        guidance = SchemaGuidance(simple_schema)
        result = guidance.generate_simple_guide()

        assert "execution_description" in result
        assert "must have a length between 2 and 1000 characters" in result

    def test_simple_guide_complex_constraints(self, complex_constraints_schema):
        """Test simple guide with various constraint types."""
        guidance = SchemaGuidance(complex_constraints_schema)
        result = guidance.generate_simple_guide()

        # Test enum
        assert "enum_field" in result
        assert "must be one of ['option1', 'option2', 'option3']" in result

        # Test min only
        assert "min_only" in result
        assert "must be at least 5" in result

        # Test max only
        assert "max_only" in result
        assert "must be at most 100" in result

        # Test range
        assert "range_field" in result
        assert "must be between 10 and 50" in result

        # Test pattern
        assert "pattern_field" in result
        assert "must match pattern ^[A-Z]{2}[0-9]{4}$" in result

        # Test format
        assert "format_field" in result
        assert "must be valid email format" in result

        # Test array constraints
        assert "array_field" in result
        assert "must have between 2 and 5 items" in result
        assert "must have unique items" in result

    def test_simple_guide_empty_schema(self, empty_schema):
        """Test simple guide with empty schema."""
        guidance = SchemaGuidance(empty_schema)
        result = guidance.generate_simple_guide()

        assert result == "No constraints defined"

    def test_simple_guide_no_constraints(self, no_constraints_schema):
        """Test simple guide with schema having no constraints."""
        guidance = SchemaGuidance(no_constraints_schema)
        result = guidance.generate_simple_guide()

        # Should not include fields without constraints
        assert result == "No constraints defined"

    def test_enhanced_guide_mandatory_optional_split(self, simple_schema):
        """Test enhanced guide splits mandatory and optional fields."""
        guidance = SchemaGuidance(simple_schema)
        result = guidance.generate_enhanced_guide()

        assert "Mandatory elements:" in result
        assert "Optional elements:" in result

        # priority and subtask_id are required
        lines = result.split('\n')
        mandatory_section = '\n'.join(lines[lines.index("Mandatory elements:"):])
        optional_section = '\n'.join(lines[lines.index("Optional elements:"):])

        assert "priority (type: string)" in mandatory_section
        assert "subtask_id (type: string)" in mandatory_section
        assert "estimated_complexity (type: integer)" in optional_section
        assert "execution_description (type: string)" in optional_section

    def test_enhanced_guide_includes_types(self, simple_schema):
        """Test enhanced guide includes data types."""
        guidance = SchemaGuidance(simple_schema)
        result = guidance.generate_enhanced_guide()

        assert "(type: string)" in result
        assert "(type: integer)" in result

    def test_enhanced_guide_includes_constraints(self, simple_schema):
        """Test enhanced guide includes constraints."""
        guidance = SchemaGuidance(simple_schema)
        result = guidance.generate_enhanced_guide()

        assert "must be one of ['low', 'medium', 'high', 'critical']" in result
        assert "must be between 1 and 10" in result
        assert "must have a length between 2 and 1000 characters" in result
        assert "must match pattern ^ST[0-9]{3}$" in result

    def test_enhanced_guide_empty_schema(self, empty_schema):
        """Test enhanced guide with empty schema."""
        guidance = SchemaGuidance(empty_schema)
        result = guidance.generate_enhanced_guide()

        assert result == "No schema elements defined"

    def test_enhanced_guide_no_constraints(self, no_constraints_schema):
        """Test enhanced guide with properties but no constraints."""
        guidance = SchemaGuidance(no_constraints_schema)
        result = guidance.generate_enhanced_guide()

        # Should still show optional fields with types
        assert "Optional elements:" in result
        assert "name (type: string)" in result
        assert "age (type: number)" in result
        assert "active (type: boolean)" in result

    def test_full_guide_includes_paths(self, nested_schema):
        """Test full guide includes complete JSON paths."""
        guidance = SchemaGuidance(nested_schema)
        result = guidance.generate_full_guide()

        # Check for full paths
        assert "subtask.priority" in result
        assert "subtask.metadata.subtask_id" in result
        assert "subtask.additional_properties.estimated_complexity" in result
        assert "subtask.execution_description" in result

    def test_full_guide_includes_descriptions(self, nested_schema):
        """Test full guide includes field descriptions."""
        guidance = SchemaGuidance(nested_schema)
        result = guidance.generate_full_guide()

        assert "// Detailed description of what should be accomplished" in result
        assert "// Unique identifier following pattern: task_N or subtask_N" in result
        assert "// Estimated complexity level" in result
        assert "// Detailed description of the execution" in result

    def test_full_guide_mandatory_optional_split(self, nested_schema):
        """Test full guide splits mandatory and optional with nested paths."""
        guidance = SchemaGuidance(nested_schema)
        result = guidance.generate_full_guide()

        assert "Mandatory elements:" in result
        assert "Optional elements:" in result

        lines = result.split('\n')
        mandatory_section = '\n'.join(lines[lines.index("Mandatory elements:"):])
        optional_section = '\n'.join(lines[lines.index("Optional elements:"):])

        # Check mandatory fields
        assert "subtask.priority" in mandatory_section
        assert "subtask.metadata.subtask_id" in mandatory_section

        # Check optional fields
        assert "subtask.execution_description" in optional_section
        assert "subtask.additional_properties.estimated_complexity" in optional_section

    def test_full_guide_includes_all_info(self, nested_schema):
        """Test full guide includes paths, types, constraints, and descriptions."""
        guidance = SchemaGuidance(nested_schema)
        result = guidance.generate_full_guide()

        # Check a mandatory field has all information
        assert "subtask.priority (type: string): must be one of ['low', 'medium', 'high', 'critical'] // Detailed description of what should be accomplished" in result

        # Check an optional field has all information
        assert "subtask.additional_properties.estimated_complexity (type: integer): must be between 1 and 10 // Estimated complexity level" in result

    def test_full_guide_empty_schema(self, empty_schema):
        """Test full guide with empty schema."""
        guidance = SchemaGuidance(empty_schema)
        result = guidance.generate_full_guide()

        assert result == "No schema elements defined"

    def test_format_constraints_multiple(self):
        """Test _format_constraints with multiple constraints."""
        guidance = SchemaGuidance({"type": "object"})

        # Test multiple constraints combined
        constraints = {
            "minimum": 1,
            "maximum": 10,
            "pattern": "^[A-Z]+$"
        }
        result = guidance._format_constraints(constraints)

        assert "must be between 1 and 10" in result
        assert "must match pattern ^[A-Z]+$" in result
        assert ";" in result  # Multiple parts separated by semicolon

    def test_format_constraints_exclusive_bounds(self):
        """Test _format_constraints with exclusive bounds."""
        guidance = SchemaGuidance({"type": "object"})

        # Test exclusive minimum and maximum
        constraints = {
            "exclusiveMinimum": 0,
            "exclusiveMaximum": 100
        }
        result = guidance._format_constraints(constraints)

        assert "must be between 0 and 100" in result

    def test_format_constraints_length_combinations(self):
        """Test _format_constraints with various length constraints."""
        guidance = SchemaGuidance({"type": "object"})

        # Min length only
        result = guidance._format_constraints({"minLength": 5})
        assert "must have at least 5 characters" in result

        # Max length only
        result = guidance._format_constraints({"maxLength": 20})
        assert "must have at most 20 characters" in result

        # Both
        result = guidance._format_constraints({"minLength": 5, "maxLength": 20})
        assert "must have a length between 5 and 20 characters" in result

    def test_format_constraints_array_items(self):
        """Test _format_constraints with array item constraints."""
        guidance = SchemaGuidance({"type": "object"})

        # Min items only
        result = guidance._format_constraints({"minItems": 2})
        assert "must have at least 2 items" in result

        # Max items only
        result = guidance._format_constraints({"maxItems": 10})
        assert "must have at most 10 items" in result

        # Both
        result = guidance._format_constraints({"minItems": 2, "maxItems": 10})
        assert "must have between 2 and 10 items" in result

    def test_format_constraints_unique_items(self):
        """Test _format_constraints with uniqueItems."""
        guidance = SchemaGuidance({"type": "object"})

        result = guidance._format_constraints({"uniqueItems": True})
        assert "must have unique items" in result

        # Should not appear when False
        result = guidance._format_constraints({"uniqueItems": False})
        assert "unique" not in result

    def test_format_constraints_empty(self):
        """Test _format_constraints with empty dict."""
        guidance = SchemaGuidance({"type": "object"})

        result = guidance._format_constraints({})
        assert result == ""

    def test_output_consistency(self, simple_schema):
        """Test that output is consistent across multiple calls."""
        guidance = SchemaGuidance(simple_schema)

        result1 = guidance.generate_simple_guide()
        result2 = guidance.generate_simple_guide()
        assert result1 == result2

        result3 = guidance.generate_enhanced_guide()
        result4 = guidance.generate_enhanced_guide()
        assert result3 == result4

        result5 = guidance.generate_full_guide()
        result6 = guidance.generate_full_guide()
        assert result5 == result6

    def test_sorted_output(self, simple_schema):
        """Test that fields are sorted alphabetically in output."""
        guidance = SchemaGuidance(simple_schema)
        result = guidance.generate_simple_guide()

        lines = [line for line in result.split('\n') if line.startswith('- ')]
        field_names = [line.split(':')[0].replace('- ', '') for line in lines]

        # Check that field names are in sorted order
        assert field_names == sorted(field_names)

    def test_real_world_subtask_schema(self):
        """Test with a realistic subtask schema."""
        schema = {
            "type": "object",
            "required": ["subtask_id", "description", "priority"],
            "properties": {
                "subtask_id": {
                    "type": "string",
                    "pattern": "^ST[0-9]{3}$",
                    "description": "Unique subtask identifier"
                },
                "description": {
                    "type": "string",
                    "minLength": 10,
                    "maxLength": 500,
                    "description": "Detailed task description"
                },
                "priority": {
                    "type": "string",
                    "enum": ["low", "medium", "high", "critical"],
                    "description": "Task priority level"
                },
                "estimated_hours": {
                    "type": "number",
                    "minimum": 0.5,
                    "maximum": 40,
                    "description": "Estimated hours to complete"
                },
                "tags": {
                    "type": "array",
                    "items": {"type": "string"},
                    "minItems": 1,
                    "maxItems": 5,
                    "description": "Categorization tags"
                },
                "assignee_email": {
                    "type": "string",
                    "format": "email",
                    "description": "Email of assigned person"
                }
            }
        }

        guidance = SchemaGuidance(schema)

        # Test simple guide
        simple = guidance.generate_simple_guide()
        assert "subtask_id" in simple
        assert "must match pattern ^ST[0-9]{3}$" in simple

        # Test enhanced guide
        enhanced = guidance.generate_enhanced_guide()
        assert "Mandatory elements:" in enhanced
        assert "Optional elements:" in enhanced
        assert "subtask_id (type: string)" in enhanced
        assert "estimated_hours (type: number)" in enhanced

        # Test full guide
        full = guidance.generate_full_guide()
        assert "// Unique subtask identifier" in full
        assert "// Task priority level" in full
