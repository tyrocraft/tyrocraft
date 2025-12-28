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


class TestSchemaManagerAllOfResolution:
    """Tests for allOf pattern resolution used in prompt builder input schemas."""

    @pytest.fixture
    def allof_schema_dir(self):
        """Create schema directory with allOf-based schemas."""
        with tempfile.TemporaryDirectory() as tmpdir:
            schema_dir = Path(tmpdir) / "schemas"
            schema_dir.mkdir()

            # Create a base schema
            base_schema = {
                "$schema": "http://json-schema.org/draft-07/schema#",
                "title": "Base Schema",
                "type": "object",
                "required": ["name"],
                "properties": {
                    "name": {"type": "string"},
                    "value": {"type": "number"}
                }
            }
            with open(schema_dir / "base.json", "w") as f:
                json.dump(base_schema, f)

            # Create a schema that extends base using allOf
            extended_schema = {
                "$schema": "http://json-schema.org/draft-07/schema#",
                "title": "Extended Schema",
                "description": "Extends base schema with allOf",
                "allOf": [
                    {"$ref": "base.json"}
                ]
            }
            with open(schema_dir / "extended.json", "w") as f:
                json.dump(extended_schema, f)

            # Create a common directory with enum definitions
            common_dir = schema_dir / "common"
            common_dir.mkdir()

            enums_schema = {
                "$schema": "http://json-schema.org/draft-07/schema#",
                "title": "Common Enums",
                "$defs": {
                    "status": {
                        "type": "string",
                        "enum": ["active", "inactive", "pending"]
                    },
                    "priority": {
                        "type": "string",
                        "enum": ["low", "medium", "high"]
                    }
                }
            }
            with open(common_dir / "enums.json", "w") as f:
                json.dump(enums_schema, f)

            # Create a schema that references common enums
            with_enum_ref = {
                "$schema": "http://json-schema.org/draft-07/schema#",
                "title": "With Enum Refs",
                "type": "object",
                "properties": {
                    "status": {"$ref": "common/enums.json#/$defs/status"},
                    "priority": {"$ref": "common/enums.json#/$defs/priority"}
                }
            }
            with open(schema_dir / "with_enum_ref.json", "w") as f:
                json.dump(with_enum_ref, f)

            yield str(schema_dir)

    def test_allof_preserves_title_and_description(self, allof_schema_dir):
        """Test that allOf pattern preserves title and description after resolution."""
        manager = SchemaManager(allof_schema_dir)
        schema = manager.get_resolved_schema("extended")

        # Title and description should be preserved (unlike root-level $ref)
        assert schema.get("title") == "Extended Schema"
        assert schema.get("description") == "Extends base schema with allOf"

    def test_allof_resolves_referenced_properties(self, allof_schema_dir):
        """Test that allOf resolves the referenced schema properties."""
        manager = SchemaManager(allof_schema_dir)
        schema = manager.get_resolved_schema("extended")

        # allOf should contain resolved schema
        assert "allOf" in schema
        assert len(schema["allOf"]) == 1

        # The referenced schema should have its properties resolved
        ref_schema = schema["allOf"][0]
        assert "properties" in ref_schema
        assert "name" in ref_schema["properties"]

    def test_enum_ref_resolution(self, allof_schema_dir):
        """Test that $ref to common enum definitions are resolved."""
        manager = SchemaManager(allof_schema_dir)
        schema = manager.get_resolved_schema("with_enum_ref")

        # Status enum should be resolved
        status_prop = schema["properties"]["status"]
        assert "enum" in status_prop
        assert status_prop["enum"] == ["active", "inactive", "pending"]

        # Priority enum should be resolved
        priority_prop = schema["properties"]["priority"]
        assert "enum" in priority_prop
        assert priority_prop["enum"] == ["low", "medium", "high"]

    def test_validation_with_allof_schema(self, allof_schema_dir):
        """Test that validation works correctly with allOf-based schemas."""
        manager = SchemaManager(allof_schema_dir)

        # Valid data
        valid_data = {"name": "test", "value": 42}
        is_valid, errors = manager.validate(valid_data, "extended")
        assert is_valid is True
        assert errors == []

        # Invalid data - missing required field
        invalid_data = {"value": 42}
        is_valid, errors = manager.validate(invalid_data, "extended")
        assert is_valid is False
        assert len(errors) > 0

    def test_validation_with_enum_refs(self, allof_schema_dir):
        """Test validation with resolved enum references."""
        manager = SchemaManager(allof_schema_dir)

        # Valid enum values
        valid_data = {"status": "active", "priority": "high"}
        is_valid, errors = manager.validate(valid_data, "with_enum_ref")
        assert is_valid is True

        # Invalid enum value
        invalid_data = {"status": "unknown", "priority": "high"}
        is_valid, errors = manager.validate(invalid_data, "with_enum_ref")
        assert is_valid is False
        assert any("unknown" in err.lower() or "status" in err.lower() for err in errors)


class TestRealSchemaIntegration:
    """Integration tests using actual project schemas."""

    @pytest.fixture
    def real_schema_manager(self):
        """Create SchemaManager pointing to real project schemas."""
        import os
        schema_dir = os.path.join(
            os.path.dirname(os.path.dirname(__file__)),
            "schemas"
        )
        return SchemaManager(schema_dir)

    def test_prompt_builder_input_schemas_resolve(self, real_schema_manager):
        """Test that all prompt builder input schemas can be resolved."""
        prompt_builder_schemas = [
            "chain_of_thought_prompt_builder_input_schema",
            "create_prompt_builder_input_schema",
            "few_shot_prompt_builder_input_schema",
            "react_prompt_builder_input_schema",
            "rice_prompt_builder_input_schema",
            "rtf_prompt_builder_input_schema",
            "zero_shot_prompt_builder_input_schema",
        ]

        for schema_name in prompt_builder_schemas:
            schema = real_schema_manager.get_resolved_schema(schema_name)
            # Should have title (preserved with allOf pattern)
            assert "title" in schema, f"{schema_name} missing title"
            # Should have allOf with resolved content
            assert "allOf" in schema, f"{schema_name} missing allOf"

    def test_task_decomposer_output_enum_resolution(self, real_schema_manager):
        """Test that task_decomposer_output enum refs are resolved."""
        schema = real_schema_manager.get_resolved_schema("task_decomposer_output_schema")

        # Check identified_operations uses resolved enum
        decomp = schema["properties"]["decomposition_analysis"]
        ops = decomp["properties"]["identified_operations"]
        items = ops["items"]

        assert "enum" in items, "operation_type enum should be resolved"
        assert "extraction" in items["enum"]
        assert "generation" in items["enum"]

    def test_common_enums_available(self, real_schema_manager):
        """Test that common enum definitions are properly defined."""
        schema = real_schema_manager.load_schema("common/enums")

        # Check key enum definitions exist
        defs = schema.get("$defs", {})
        assert "task_complexity" in defs, "task_complexity enum missing"
        assert "operation_type" in defs, "operation_type enum missing"
        assert "complexity_level" in defs, "complexity_level enum missing"

        # Verify enum values
        assert "simple" in defs["task_complexity"]["enum"]
        assert "moderate" in defs["task_complexity"]["enum"]
        assert "complex" in defs["task_complexity"]["enum"]


class TestSchemaResolutionIntegrity:
    """Comprehensive tests for schema resolution and token efficiency."""

    @pytest.fixture
    def real_schema_manager(self):
        """Create SchemaManager pointing to real project schemas."""
        import os
        schema_dir = os.path.join(
            os.path.dirname(os.path.dirname(__file__)),
            "schemas"
        )
        return SchemaManager(schema_dir)

    def test_all_schemas_load_without_error(self, real_schema_manager):
        """Every schema file should load without errors."""
        import os
        import glob

        schema_dir = os.path.join(
            os.path.dirname(os.path.dirname(__file__)),
            "schemas"
        )

        # Get all top-level schema files (not common/)
        schema_files = glob.glob(os.path.join(schema_dir, "*.json"))

        for schema_file in schema_files:
            name = os.path.basename(schema_file).replace('.json', '')
            schema = real_schema_manager.get_resolved_schema(name)
            assert schema is not None, f"Failed to load {name}"
            assert isinstance(schema, dict), f"{name} is not a dict"

    def test_no_unresolved_refs_in_resolved_schemas(self, real_schema_manager):
        """Resolved schemas should have no $ref keys remaining."""
        import json

        key_schemas = [
            "task_decomposer_output_schema",
            "data_contract_designer_output_schema",
            "universal_prompt_builder_input_schema",
            "model_recommender_output_schema",
        ]

        for schema_name in key_schemas:
            schema = real_schema_manager.get_resolved_schema(schema_name)
            json_str = json.dumps(schema)
            assert '"$ref"' not in json_str, f"{schema_name} has unresolved $ref"

    def test_resolved_schema_token_efficiency(self, real_schema_manager):
        """Resolved schemas should be reasonably sized for LLM consumption."""
        import json

        # Test the largest schemas
        large_schemas = [
            ("universal_prompt_builder_input_schema", 15000),  # max ~15k tokens
            ("data_contract_designer_output_schema", 15000),
            ("model_metadata_curator_output_schema", 12000),
        ]

        for schema_name, max_tokens in large_schemas:
            schema = real_schema_manager.get_resolved_schema(schema_name)
            json_str = json.dumps(schema)
            # Rough token estimate: ~4 chars per token
            estimated_tokens = len(json_str) / 4
            assert estimated_tokens < max_tokens, (
                f"{schema_name} too large: ~{int(estimated_tokens)} tokens "
                f"(max {max_tokens})"
            )

    def test_common_schemas_have_defs(self, real_schema_manager):
        """Common schemas should define reusable $defs."""
        common_schemas = [
            ("common/enums", ["complexity_level", "operation_type", "prompt_method"]),
            ("common/fields", ["identifier", "description"]),
            ("common/workflow", ["position_in_workflow", "execution_dependencies"]),
            ("common/subtask", ["subtask_core", "subtask_package"]),
        ]

        for schema_path, expected_defs in common_schemas:
            schema = real_schema_manager.load_schema(schema_path)
            defs = schema.get("$defs", {})
            for def_name in expected_defs:
                assert def_name in defs, f"{schema_path} missing $defs/{def_name}"

    def test_schema_validation_works_with_resolved_schemas(self, real_schema_manager):
        """Validation should work correctly with resolved schemas."""
        # Get resolved schema
        schema = real_schema_manager.get_resolved_schema("task_decomposer_input_schema")

        # Valid data
        valid_data = {
            "task_description": "This is a test task that needs decomposition"
        }
        is_valid, errors = real_schema_manager.validate_with_schema(valid_data, schema)
        assert is_valid is True, f"Valid data failed: {errors}"

        # Invalid data - missing required field
        invalid_data = {}
        is_valid, errors = real_schema_manager.validate_with_schema(invalid_data, schema)
        assert is_valid is False
        assert len(errors) > 0

    def test_allof_schemas_validate_correctly(self, real_schema_manager):
        """Schemas using allOf pattern should validate correctly."""
        # These schemas use allOf to extend universal_prompt_builder_input_schema
        allof_schemas = [
            "chain_of_thought_prompt_builder_input_schema",
            "react_prompt_builder_input_schema",
        ]

        for schema_name in allof_schemas:
            schema = real_schema_manager.get_resolved_schema(schema_name)

            # The schema should have allOf with resolved references
            assert "allOf" in schema, f"{schema_name} missing allOf"

            # The allOf should contain resolved objects, not $ref
            for item in schema["allOf"]:
                assert "$ref" not in item, f"{schema_name} has unresolved $ref in allOf"
