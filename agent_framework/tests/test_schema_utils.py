"""Tests for schema_utils module."""

import pytest

from agent_framework.core.schema_utils import (
    build_field_path,
    extract_field_paths,
    get_field_schema_by_path,
    get_value_by_path,
    normalize_type,
    traverse_schema_properties,
)


class TestBuildFieldPath:
    """Tests for build_field_path function."""

    def test_build_field_path_no_prefix(self):
        """Test building field path without prefix."""
        path = build_field_path("", "field")
        assert path == "field"

    def test_build_field_path_with_prefix(self):
        """Test building field path with prefix."""
        path = build_field_path("parent", "field")
        assert path == "parent.field"

    def test_build_field_path_nested(self):
        """Test building nested field path."""
        path1 = build_field_path("", "level1")
        path2 = build_field_path(path1, "level2")
        path3 = build_field_path(path2, "level3")
        assert path3 == "level1.level2.level3"


class TestNormalizeType:
    """Tests for normalize_type function."""

    def test_normalize_single_type(self):
        """Test normalizing single type."""
        result = normalize_type("string")
        assert result == "string"

    def test_normalize_multiple_types(self):
        """Test normalizing multiple types."""
        result = normalize_type(["string", "number"])
        assert result == "string | number"

    def test_normalize_multiple_types_with_null(self):
        """Test normalizing types including null."""
        result = normalize_type(["string", "null"])
        assert result == "string | null"


class TestGetFieldSchemaByPath:
    """Tests for get_field_schema_by_path function."""

    def test_get_top_level_field(self):
        """Test getting top-level field schema."""
        schema = {"type": "object", "properties": {"name": {"type": "string", "minLength": 1}}}

        field_schema = get_field_schema_by_path(schema, "name")
        assert field_schema is not None
        assert field_schema["type"] == "string"
        assert field_schema["minLength"] == 1

    def test_get_nested_field(self):
        """Test getting nested field schema."""
        schema = {
            "type": "object",
            "properties": {
                "user": {
                    "type": "object",
                    "properties": {
                        "address": {"type": "object", "properties": {"street": {"type": "string"}}}
                    },
                }
            },
        }

        field_schema = get_field_schema_by_path(schema, "user.address.street")
        assert field_schema is not None
        assert field_schema["type"] == "string"

    def test_get_array_items_field(self):
        """Test getting field schema for array items."""
        schema = {
            "type": "object",
            "properties": {
                "tags": {
                    "type": "array",
                    "items": {"type": "object", "properties": {"id": {"type": "string"}}},
                }
            },
        }

        field_schema = get_field_schema_by_path(schema, "tags.items.id")
        assert field_schema is not None
        assert field_schema["type"] == "string"

    def test_get_nonexistent_field(self):
        """Test getting schema for nonexistent field."""
        schema = {"type": "object", "properties": {"field": {"type": "string"}}}

        field_schema = get_field_schema_by_path(schema, "nonexistent")
        assert field_schema is None

    def test_get_field_no_properties(self):
        """Test getting field when schema has no properties."""
        schema = {"type": "object"}

        field_schema = get_field_schema_by_path(schema, "field")
        assert field_schema is None


class TestGetValueByPath:
    """Tests for get_value_by_path function."""

    DATA = {
        "result": "test",
        "metadata": {"time": 1.5, "note": None},
        "items": [1, {"tags": ["a", "b"]}],
        "0": {"1": "by key"},
    }

    @pytest.mark.parametrize(
        "path, value",
        [
            ("result", "test"),
            ("metadata.time", 1.5),
            ("metadata.note", None),  # a value, not a missing field
            ("nonexistent", "missing"),
            ("metadata.nonexistent", "missing"),
            ("result.nested", "missing"),
            ("items.0", 1),
            ("items.1.tags.1", "b"),
            ("items.2", "missing"),
            ("items.-1", "missing"),
            ("items.name", "missing"),
            ("result.0", "missing"),  # a text is no list
            ("0.1", "by key"),
        ],
    )
    def test_value_or_default(self, path, value):
        assert get_value_by_path(self.DATA, path, default="missing") == value

    def test_default_is_none(self):
        assert get_value_by_path(self.DATA, "nonexistent") is None


class TestExtractFieldPaths:
    """Tests for extract_field_paths function."""

    def test_extract_simple_fields(self):
        """Test extracting simple field paths."""
        schema = {
            "type": "object",
            "properties": {"name": {"type": "string"}, "age": {"type": "number"}},
        }

        paths = extract_field_paths(schema)
        assert "name" in paths
        assert "age" in paths
        assert len(paths) == 2

    def test_extract_nested_fields(self):
        """Test extracting nested field paths."""
        schema = {
            "type": "object",
            "properties": {
                "user": {
                    "type": "object",
                    "properties": {"name": {"type": "string"}, "email": {"type": "string"}},
                }
            },
        }

        paths = extract_field_paths(schema)
        assert "user" in paths
        assert "user.name" in paths
        assert "user.email" in paths
        assert len(paths) == 3

    def test_extract_array_items_fields(self):
        """Test extracting field paths from array items."""
        schema = {
            "type": "object",
            "properties": {
                "items": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {"id": {"type": "string"}, "value": {"type": "number"}},
                    },
                }
            },
        }

        paths = extract_field_paths(schema)
        assert "items" in paths
        assert "items.items.id" in paths
        assert "items.items.value" in paths
        assert len(paths) == 3

    def test_extract_deeply_nested_fields(self):
        """Test extracting deeply nested field paths."""
        schema = {
            "type": "object",
            "properties": {
                "level1": {
                    "type": "object",
                    "properties": {
                        "level2": {"type": "object", "properties": {"level3": {"type": "string"}}}
                    },
                }
            },
        }

        paths = extract_field_paths(schema)
        assert "level1" in paths
        assert "level1.level2" in paths
        assert "level1.level2.level3" in paths

    def test_extract_empty_schema(self):
        """Test extracting from empty schema."""
        schema = {"type": "object", "properties": {}}

        paths = extract_field_paths(schema)
        assert len(paths) == 0

    def test_extract_no_properties(self):
        """Test extracting when schema has no properties."""
        schema = {"type": "object"}

        paths = extract_field_paths(schema)
        assert len(paths) == 0


class TestTraverseSchemaProperties:
    """Tests for traverse_schema_properties function."""

    def test_traverse_simple_properties(self):
        """Test traversing simple properties."""
        schema = {
            "type": "object",
            "properties": {"name": {"type": "string"}, "age": {"type": "number"}},
        }

        collected = []

        def callback(path, field_schema):
            collected.append((path, field_schema.get("type")))

        traverse_schema_properties(schema, callback)

        assert len(collected) == 2
        assert ("name", "string") in collected
        assert ("age", "number") in collected

    def test_traverse_nested_properties(self):
        """Test traversing nested properties."""
        schema = {
            "type": "object",
            "properties": {
                "user": {
                    "type": "object",
                    "properties": {
                        "name": {"type": "string"},
                        "address": {"type": "object", "properties": {"street": {"type": "string"}}},
                    },
                }
            },
        }

        collected = []

        def callback(path, field_schema):
            collected.append(path)

        traverse_schema_properties(schema, callback)

        assert "user" in collected
        assert "user.name" in collected
        assert "user.address" in collected
        assert "user.address.street" in collected

    def test_traverse_array_items(self):
        """Test traversing array item properties."""
        schema = {
            "type": "object",
            "properties": {
                "tags": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {"id": {"type": "string"}, "label": {"type": "string"}},
                    },
                }
            },
        }

        collected = []

        def callback(path, field_schema):
            collected.append(path)

        traverse_schema_properties(schema, callback)

        assert "tags" in collected
        assert "tags.items.id" in collected
        assert "tags.items.label" in collected

    def test_traverse_with_state(self):
        """Test traversing with stateful callback."""
        schema = {
            "type": "object",
            "properties": {
                "field1": {"type": "string", "minLength": 1},
                "field2": {"type": "number", "minimum": 0},
            },
        }

        constraints = {}

        def collect_constraints(path, field_schema):
            field_constraints = {}
            if "minLength" in field_schema:
                field_constraints["minLength"] = field_schema["minLength"]
            if "minimum" in field_schema:
                field_constraints["minimum"] = field_schema["minimum"]
            if field_constraints:
                constraints[path] = field_constraints

        traverse_schema_properties(schema, collect_constraints)

        assert "field1" in constraints
        assert constraints["field1"]["minLength"] == 1
        assert "field2" in constraints
        assert constraints["field2"]["minimum"] == 0

    def test_traverse_empty_schema(self):
        """Test traversing empty schema."""
        schema = {"type": "object", "properties": {}}

        collected = []

        def callback(path, field_schema):
            collected.append(path)

        traverse_schema_properties(schema, callback)

        assert len(collected) == 0
