"""Tests for SchemaValidator class."""

import pytest
from jsonschema import Draft7Validator
from jsonschema.exceptions import SchemaError

from agent_framework.core import SchemaValidator, schema_validator
from agent_framework.core.schema_validator import check_schema


class TestSchemaValidator:
    """Test suite for SchemaValidator class."""

    @pytest.fixture
    def simple_schema(self):
        """Create a simple test schema."""
        return {
            "$schema": "http://json-schema.org/draft-07/schema#",
            "type": "object",
            "required": ["name", "age"],
            "properties": {
                "name": {"type": "string", "minLength": 1, "maxLength": 100},
                "age": {"type": "number", "minimum": 0, "maximum": 120},
                "email": {"type": "string", "format": "email"},
                "status": {"type": "string", "enum": ["active", "inactive", "pending"]},
            },
        }

    @pytest.fixture
    def nested_schema(self):
        """Create a schema with nested properties."""
        return {
            "type": "object",
            "required": ["user", "metadata"],
            "properties": {
                "user": {
                    "type": "object",
                    "required": ["name", "address"],
                    "properties": {
                        "name": {"type": "string"},
                        "address": {
                            "type": "object",
                            "required": ["street", "city"],
                            "properties": {
                                "street": {"type": "string"},
                                "city": {"type": "string"},
                                "zip": {"type": "string", "pattern": "^\\d{5}$"},
                            },
                        },
                    },
                },
                "metadata": {
                    "type": "object",
                    "properties": {
                        "tags": {
                            "type": "array",
                            "items": {"type": "string"},
                            "minItems": 1,
                            "maxItems": 10,
                        }
                    },
                },
            },
        }

    def test_validate_valid_data(self, simple_schema):
        """Test validating data that matches schema."""
        data = {"name": "Alice", "age": 30}
        is_valid, errors = SchemaValidator.validate(data, simple_schema)

        assert is_valid is True
        assert errors == []

    def test_validate_invalid_data_missing_field(self, simple_schema):
        """Test validating data with missing required field."""
        data = {"name": "Alice"}  # Missing 'age'
        is_valid, errors = SchemaValidator.validate(data, simple_schema)

        assert is_valid is False
        assert len(errors) > 0
        assert any("age" in err.lower() for err in errors)

    def test_validate_invalid_data_wrong_type(self, simple_schema):
        """Test validating data with wrong type."""
        data = {"name": "Alice", "age": "thirty"}  # age should be number
        is_valid, errors = SchemaValidator.validate(data, simple_schema)

        assert is_valid is False
        assert len(errors) > 0

    def test_validate_invalid_data_constraint_violation(self, simple_schema):
        """Test validating data that violates constraints."""
        data = {"name": "Alice", "age": -5}  # age minimum is 0
        is_valid, errors = SchemaValidator.validate(data, simple_schema)

        assert is_valid is False
        assert len(errors) > 0

    def test_extract_constraints_simple(self, simple_schema):
        """Test extracting constraints from a simple schema."""
        constraints = SchemaValidator.extract_constraints(simple_schema)

        assert "name" in constraints
        assert constraints["name"]["minLength"] == 1
        assert constraints["name"]["maxLength"] == 100

        assert "age" in constraints
        assert constraints["age"]["minimum"] == 0
        assert constraints["age"]["maximum"] == 120

        assert "email" in constraints
        assert constraints["email"]["format"] == "email"

        assert "status" in constraints
        assert constraints["status"]["enum"] == ["active", "inactive", "pending"]

    def test_extract_constraints_nested(self, nested_schema):
        """Test extracting constraints from nested schema."""
        constraints = SchemaValidator.extract_constraints(nested_schema)

        assert "user.address.zip" in constraints
        assert constraints["user.address.zip"]["pattern"] == "^\\d{5}$"

        assert "metadata.tags" in constraints
        assert constraints["metadata.tags"]["minItems"] == 1
        assert constraints["metadata.tags"]["maxItems"] == 10

    def test_extract_required_fields_simple(self, simple_schema):
        """Test extracting required fields from simple schema."""
        required = SchemaValidator.extract_required_fields(simple_schema)

        assert "name" in required
        assert "age" in required
        assert "email" not in required  # Optional
        assert "status" not in required  # Optional

    def test_extract_required_fields_nested(self, nested_schema):
        """Test extracting required fields from nested schema."""
        required = SchemaValidator.extract_required_fields(nested_schema)

        assert "user" in required
        assert "metadata" in required
        assert "user.name" in required
        assert "user.address" in required
        assert "user.address.street" in required
        assert "user.address.city" in required
        assert "user.address.zip" not in required  # Optional

    def test_extract_data_types_simple(self, simple_schema):
        """Test extracting data types from simple schema."""
        types = SchemaValidator.extract_data_types(simple_schema)

        assert types["_root"] == "object"
        assert types["name"] == "string"
        assert types["age"] == "number"
        assert types["email"] == "string"
        assert types["status"] == "string"

    def test_extract_data_types_nested(self, nested_schema):
        """Test extracting data types from nested schema."""
        types = SchemaValidator.extract_data_types(nested_schema)

        assert types["user"] == "object"
        assert types["user.name"] == "string"
        assert types["user.address"] == "object"
        assert types["user.address.street"] == "string"
        assert types["user.address.city"] == "string"
        assert types["metadata"] == "object"
        assert types["metadata.tags"] == "array"

    def test_get_field_schema(self, nested_schema):
        """Test getting schema for a specific field."""
        field_schema = SchemaValidator.get_field_schema(nested_schema, "user.address.zip")

        assert field_schema is not None
        assert field_schema["type"] == "string"
        assert field_schema["pattern"] == "^\\d{5}$"

    def test_get_field_schema_not_found(self, simple_schema):
        """Test getting schema for non-existent field."""
        field_schema = SchemaValidator.get_field_schema(simple_schema, "nonexistent.field")

        assert field_schema is None

    def test_is_field_optional(self, simple_schema):
        """Test checking if field is optional."""
        # Required field
        assert SchemaValidator.is_field_optional(simple_schema, "name") is False
        assert SchemaValidator.is_field_optional(simple_schema, "age") is False

        # Optional field
        assert SchemaValidator.is_field_optional(simple_schema, "email") is True
        assert SchemaValidator.is_field_optional(simple_schema, "status") is True


class TestSchemaValidatorEdgeCases:
    """Test edge cases and error conditions."""

    def test_validate_empty_data(self):
        """Test validating empty data against schema."""
        schema = {"type": "object", "required": ["field"]}
        data = {}

        is_valid, errors = SchemaValidator.validate(data, schema)
        assert is_valid is False
        assert len(errors) > 0

    def test_extract_constraints_no_constraints(self):
        """Test extracting constraints from schema without constraints."""
        schema = {"type": "object", "properties": {"field": {"type": "string"}}}

        constraints = SchemaValidator.extract_constraints(schema)
        # Should be empty or not contain 'field' with constraints
        assert len(constraints) == 0 or "field" not in constraints

    def test_extract_required_fields_no_required(self):
        """Test extracting required fields when none are required."""
        schema = {"type": "object", "properties": {"field": {"type": "string"}}}

        required = SchemaValidator.extract_required_fields(schema)
        assert len(required) == 0

    def test_multiple_types(self):
        """Test extracting types for fields with multiple types."""
        schema = {"type": "object", "properties": {"flexible": {"type": ["string", "number"]}}}

        types = SchemaValidator.extract_data_types(schema)
        assert "string | number" in types["flexible"]

    def test_array_items_schema(self):
        """Test extracting information from array items."""
        schema = {
            "type": "object",
            "properties": {
                "items": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "required": ["id"],
                        "properties": {
                            "id": {"type": "string"},
                            "value": {"type": "number", "minimum": 0},
                        },
                    },
                }
            },
            "required": ["items"],
        }

        # Test required fields
        required = SchemaValidator.extract_required_fields(schema)
        assert "items" in required
        assert "items.items.id" in required

        # Test constraints
        constraints = SchemaValidator.extract_constraints(schema)
        assert "items.items.value" in constraints
        assert constraints["items.items.value"]["minimum"] == 0

        # Test types
        types = SchemaValidator.extract_data_types(schema)
        assert types["items"] == "array"
        assert types["items.items.id"] == "string"
        assert types["items.items.value"] == "number"


class TestCheckSchema:
    """Schemas are checked once per content (they come back for every node and run)."""

    @pytest.fixture(autouse=True)
    def checked(self, monkeypatch: pytest.MonkeyPatch) -> list:
        checked: list = []
        check = Draft7Validator.check_schema

        def spy(schema):
            checked.append(schema)
            check(schema)

        monkeypatch.setattr(schema_validator, "_valid_schemas", {})
        monkeypatch.setattr(schema_validator.Draft7Validator, "check_schema", spy)
        return checked

    def test_a_valid_schema_is_checked_once_until_it_changes(self, checked: list) -> None:
        schema = {"type": "object", "required": ["a"]}
        check_schema(schema)
        check_schema({"type": "object", "required": ["a"]})
        assert len(checked) == 1
        schema["required"] = "a"  # the same object, no longer valid
        with pytest.raises(SchemaError):
            check_schema(schema)

    def test_an_invalid_schema_is_refused_every_time(self, checked: list) -> None:
        for _ in range(2):
            with pytest.raises(SchemaError):
                check_schema({"type": "objekt"})
        assert len(checked) == 2

    def test_a_tuple_is_not_taken_for_a_list(self) -> None:
        check_schema({"required": ["a"]})
        with pytest.raises(SchemaError):
            check_schema({"required": ("a",)})

    def test_the_number_kept_is_bounded(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(schema_validator, "_MAX_VALID_SCHEMAS", 3)
        for i in range(10):
            check_schema({"minimum": i})
        assert len(schema_validator._valid_schemas) <= 3
