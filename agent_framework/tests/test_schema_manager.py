"""Tests for SchemaManager class."""

import json
import os
import tempfile
from pathlib import Path

import pytest

from agent_framework.core import SchemaManager


class TestSchemaManager:
    """Test suite for SchemaManager class."""

    @pytest.fixture
    def temp_schema_dir(self):
        """Create a temporary directory with test schemas."""
        with tempfile.TemporaryDirectory() as tmpdir:
            schema_dir = Path(tmpdir) / "schemas"
            schema_dir.mkdir()

            # Create a simple schema
            simple_schema = {
                "$schema": "http://json-schema.org/draft-07/schema#",
                "type": "object",
                "required": ["name", "age"],
                "properties": {
                    "name": {"type": "string"},
                    "age": {"type": "number", "minimum": 0}
                }
            }
            with open(schema_dir / "simple.json", "w") as f:
                json.dump(simple_schema, f)

            # Create a schema with $ref
            person_schema = {
                "$schema": "http://json-schema.org/draft-07/schema#",
                "type": "object",
                "required": ["person", "status"],
                "properties": {
                    "person": {"$ref": "simple.json"},
                    "status": {"type": "string", "enum": ["active", "inactive"]}
                }
            }
            with open(schema_dir / "with_ref.json", "w") as f:
                json.dump(person_schema, f)

            # Create an invalid JSON file
            with open(schema_dir / "invalid.json", "w") as f:
                f.write("{invalid json")

            # Create a nested directory with schema
            nested_dir = schema_dir / "common"
            nested_dir.mkdir()
            common_schema = {
                "$schema": "http://json-schema.org/draft-07/schema#",
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                    "timestamp": {"type": "string", "format": "date-time"}
                }
            }
            with open(nested_dir / "metadata.json", "w") as f:
                json.dump(common_schema, f)

            yield str(schema_dir)

    def test_initialization(self, temp_schema_dir):
        """Test SchemaManager initialization."""
        manager = SchemaManager(temp_schema_dir)
        assert manager.schema_directory == Path(temp_schema_dir)
        assert isinstance(manager._schema_cache, dict)
        assert isinstance(manager._resolved_cache, dict)

    def test_load_schema_success(self, temp_schema_dir):
        """Test loading a valid schema."""
        manager = SchemaManager(temp_schema_dir)
        schema = manager.load_schema("simple")

        assert isinstance(schema, dict)
        assert schema["type"] == "object"
        assert "name" in schema["properties"]
        assert "age" in schema["properties"]

    def test_load_schema_with_extension(self, temp_schema_dir):
        """Test loading schema with .json extension."""
        manager = SchemaManager(temp_schema_dir)
        schema = manager.load_schema("simple.json")

        assert isinstance(schema, dict)
        assert schema["type"] == "object"

    def test_load_schema_caching(self, temp_schema_dir):
        """Test that schemas are cached."""
        manager = SchemaManager(temp_schema_dir)

        # Load twice
        schema1 = manager.load_schema("simple")
        schema2 = manager.load_schema("simple")

        # Should be the same object (from cache)
        assert schema1 is schema2
        assert "simple" in manager._schema_cache

    def test_load_schema_not_found(self, temp_schema_dir):
        """Test loading non-existent schema."""
        manager = SchemaManager(temp_schema_dir)

        with pytest.raises(FileNotFoundError) as exc_info:
            manager.load_schema("nonexistent")

        assert "Schema file not found" in str(exc_info.value)
        assert "nonexistent.json" in str(exc_info.value)

    def test_load_invalid_json(self, temp_schema_dir):
        """Test loading file with invalid JSON."""
        manager = SchemaManager(temp_schema_dir)

        with pytest.raises(json.JSONDecodeError):
            manager.load_schema("invalid")

    def test_get_resolved_schema_simple(self, temp_schema_dir):
        """Test resolving schema without references."""
        manager = SchemaManager(temp_schema_dir)
        resolved = manager.get_resolved_schema("simple")

        assert isinstance(resolved, dict)
        assert resolved["type"] == "object"
        assert "name" in resolved["properties"]

    def test_get_resolved_schema_with_ref(self, temp_schema_dir):
        """Test resolving schema with $ref."""
        manager = SchemaManager(temp_schema_dir)
        resolved = manager.get_resolved_schema("with_ref")

        assert isinstance(resolved, dict)
        # The $ref should be resolved
        assert "person" in resolved["properties"]

        # Check that $ref was resolved
        person_prop = resolved["properties"]["person"]
        if "$ref" in person_prop:
            # If not resolved, this is an error in our implementation
            pytest.fail("$ref was not resolved")

        # person should now have the properties from simple.json
        # Note: depending on resolution strategy, it might be inline
        assert "status" in resolved["properties"]

    def test_get_resolved_schema_caching(self, temp_schema_dir):
        """Test that resolved schemas are cached."""
        manager = SchemaManager(temp_schema_dir)

        resolved1 = manager.get_resolved_schema("simple")
        resolved2 = manager.get_resolved_schema("simple")

        assert resolved1 is resolved2
        assert "simple" in manager._resolved_cache

    def test_validate_valid_data(self, temp_schema_dir):
        """Test validating data that matches schema."""
        manager = SchemaManager(temp_schema_dir)
        data = {"name": "Alice", "age": 30}

        is_valid, errors = manager.validate(data, "simple")

        assert is_valid is True
        assert errors == []

    def test_validate_invalid_data_missing_field(self, temp_schema_dir):
        """Test validating data with missing required field."""
        manager = SchemaManager(temp_schema_dir)
        data = {"name": "Alice"}  # Missing 'age'

        is_valid, errors = manager.validate(data, "simple")

        assert is_valid is False
        assert len(errors) > 0
        assert any("age" in err.lower() for err in errors)

    def test_validate_invalid_data_wrong_type(self, temp_schema_dir):
        """Test validating data with wrong type."""
        manager = SchemaManager(temp_schema_dir)
        data = {"name": "Alice", "age": "thirty"}  # age should be number

        is_valid, errors = manager.validate(data, "simple")

        assert is_valid is False
        assert len(errors) > 0

    def test_validate_invalid_data_constraint_violation(self, temp_schema_dir):
        """Test validating data that violates constraints."""
        manager = SchemaManager(temp_schema_dir)
        data = {"name": "Alice", "age": -5}  # age minimum is 0

        is_valid, errors = manager.validate(data, "simple")

        assert is_valid is False
        assert len(errors) > 0

    def test_validate_with_schema(self, temp_schema_dir):
        """Test validating with a provided schema object."""
        manager = SchemaManager(temp_schema_dir)
        schema = manager.get_resolved_schema("simple")
        data = {"name": "Bob", "age": 25}

        is_valid, errors = manager.validate_with_schema(data, schema)

        assert is_valid is True
        assert errors == []

    def test_validate_with_schema_invalid(self, temp_schema_dir):
        """Test validate_with_schema with invalid data."""
        manager = SchemaManager(temp_schema_dir)
        schema = manager.get_resolved_schema("simple")
        data = {"name": 123, "age": 25}  # name should be string

        is_valid, errors = manager.validate_with_schema(data, schema)

        assert is_valid is False
        assert len(errors) > 0

    def test_validate_with_schema_static_method(self, temp_schema_dir):
        """Test validate_with_schema as a static method."""
        manager = SchemaManager(temp_schema_dir)
        schema = manager.get_resolved_schema("simple")

        # Valid data
        valid_data = {"name": "Alice", "age": 30}
        is_valid, errors = SchemaManager.validate_with_schema(valid_data, schema)

        assert is_valid is True
        assert errors == []

        # Invalid data
        invalid_data = {"name": "Bob"}  # Missing age
        is_valid, errors = SchemaManager.validate_with_schema(invalid_data, schema)

        assert is_valid is False
        assert len(errors) > 0

    def test_validate_with_schema_static_without_instance(self):
        """Test validate_with_schema can be used without SchemaManager instance."""
        # Define schema directly
        schema = {
            "$schema": "http://json-schema.org/draft-07/schema#",
            "type": "object",
            "required": ["name", "age"],
            "properties": {
                "name": {"type": "string"},
                "age": {"type": "number", "minimum": 0}
            }
        }

        # Valid data
        valid_data = {"name": "Charlie", "age": 25}
        is_valid, errors = SchemaManager.validate_with_schema(valid_data, schema)

        assert is_valid is True
        assert errors == []

        # Invalid data
        invalid_data = {"name": "Dave", "age": -5}  # age < 0
        is_valid, errors = SchemaManager.validate_with_schema(invalid_data, schema)

        assert is_valid is False
        assert len(errors) > 0
        assert any("age" in err.lower() for err in errors)

    def test_preload_schemas(self, temp_schema_dir):
        """Test preloading multiple schemas."""
        manager = SchemaManager(temp_schema_dir)

        # Preload schemas
        manager.preload_schemas(["simple", "with_ref"])

        # Check that they're in cache
        assert "simple" in manager._resolved_cache
        assert "with_ref" in manager._resolved_cache

    def test_clear_cache(self, temp_schema_dir):
        """Test clearing the cache."""
        manager = SchemaManager(temp_schema_dir)

        # Load some schemas
        manager.load_schema("simple")
        manager.get_resolved_schema("simple")

        assert "simple" in manager._schema_cache
        assert "simple" in manager._resolved_cache

        # Clear cache
        manager.clear_cache()

        assert "simple" not in manager._schema_cache
        assert "simple" not in manager._resolved_cache

    def test_error_messages_include_context(self, temp_schema_dir):
        """Test that validation errors include helpful context."""
        manager = SchemaManager(temp_schema_dir)
        data = {"name": "Alice", "age": "not a number"}

        is_valid, errors = manager.validate(data, "simple")

        assert is_valid is False
        assert len(errors) > 0

        # Check that error includes field path
        error_text = " ".join(errors)
        assert "age" in error_text.lower()

    def test_concurrent_access(self, temp_schema_dir):
        """Test thread-safe concurrent access."""
        import threading

        manager = SchemaManager(temp_schema_dir)
        results = []
        errors = []

        def load_and_validate():
            try:
                schema = manager.get_resolved_schema("simple")
                data = {"name": "Test", "age": 20}
                is_valid, errs = manager.validate_with_schema(data, schema)
                results.append(is_valid)
            except Exception as e:
                errors.append(e)

        # Create multiple threads
        threads = [threading.Thread(target=load_and_validate) for _ in range(10)]

        # Start all threads
        for t in threads:
            t.start()

        # Wait for completion
        for t in threads:
            t.join()

        # Check results
        assert len(errors) == 0, f"Errors occurred: {errors}"
        assert all(results), "Some validations failed"
        assert len(results) == 10


class TestSchemaManagerEdgeCases:
    """Test edge cases and error conditions."""

    def test_nonexistent_directory(self):
        """Test initialization with non-existent directory."""
        with tempfile.TemporaryDirectory() as tmpdir:
            nonexistent = Path(tmpdir) / "does_not_exist"
            manager = SchemaManager(str(nonexistent))

            # Directory should be created
            assert manager.schema_directory.exists()

    def test_empty_directory(self):
        """Test with empty schema directory."""
        with tempfile.TemporaryDirectory() as tmpdir:
            manager = SchemaManager(tmpdir)

            with pytest.raises(FileNotFoundError):
                manager.load_schema("anything")

    def test_schema_not_object(self):
        """Test schema file that doesn't contain an object."""
        with tempfile.TemporaryDirectory() as tmpdir:
            schema_file = Path(tmpdir) / "array_schema.json"
            with open(schema_file, "w") as f:
                json.dump(["not", "an", "object"], f)

            manager = SchemaManager(tmpdir)

            with pytest.raises(ValueError) as exc_info:
                manager.load_schema("array_schema")

            assert "must contain a JSON object" in str(exc_info.value)
