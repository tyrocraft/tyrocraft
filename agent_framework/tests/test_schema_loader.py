"""Tests for SchemaLoader class."""

import json
import tempfile
from pathlib import Path

import pytest

from agent_framework.core import SchemaLoader, SchemaReferenceError


class TestSchemaLoader:
    """Test suite for SchemaLoader class."""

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
                "properties": {"name": {"type": "string"}, "age": {"type": "number", "minimum": 0}},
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
                    "status": {"type": "string", "enum": ["active", "inactive"]},
                },
            }
            with open(schema_dir / "with_ref.json", "w") as f:
                json.dump(person_schema, f)

            # Create an invalid JSON file
            with open(schema_dir / "invalid.json", "w") as f:
                f.write("{invalid json")

            yield str(schema_dir)

    def test_initialization(self, temp_schema_dir):
        """Test SchemaLoader initialization."""
        loader = SchemaLoader(temp_schema_dir)
        assert loader.schema_directory == Path(temp_schema_dir)
        assert isinstance(loader._schema_cache, dict)
        assert isinstance(loader._resolved_cache, dict)

    def test_load_schema_success(self, temp_schema_dir):
        """Test loading a valid schema."""
        loader = SchemaLoader(temp_schema_dir)
        schema = loader.load_schema("simple")

        assert isinstance(schema, dict)
        assert schema["type"] == "object"
        assert "name" in schema["properties"]
        assert "age" in schema["properties"]

    def test_load_schema_with_extension(self, temp_schema_dir):
        """Test loading schema with .json extension."""
        loader = SchemaLoader(temp_schema_dir)
        schema = loader.load_schema("simple.json")

        assert isinstance(schema, dict)
        assert schema["type"] == "object"

    def test_load_schema_caching(self, temp_schema_dir):
        """Test that schemas are cached."""
        loader = SchemaLoader(temp_schema_dir)

        # Load twice
        schema1 = loader.load_schema("simple")
        schema2 = loader.load_schema("simple")

        # Should be the same object (from cache)
        assert schema1 is schema2
        assert "simple" in loader._schema_cache

    def test_load_schema_not_found(self, temp_schema_dir):
        """Test loading non-existent schema."""
        loader = SchemaLoader(temp_schema_dir)

        with pytest.raises(FileNotFoundError) as exc_info:
            loader.load_schema("nonexistent")

        assert "Schema file not found" in str(exc_info.value)
        assert "nonexistent.json" in str(exc_info.value)

    def test_load_invalid_json(self, temp_schema_dir):
        """Test loading file with invalid JSON."""
        loader = SchemaLoader(temp_schema_dir)

        with pytest.raises(json.JSONDecodeError):
            loader.load_schema("invalid")

    def test_get_resolved_schema_simple(self, temp_schema_dir):
        """Test resolving schema without references."""
        loader = SchemaLoader(temp_schema_dir)
        resolved = loader.get_resolved_schema("simple")

        assert isinstance(resolved, dict)
        assert resolved["type"] == "object"
        assert "name" in resolved["properties"]

    def test_get_resolved_schema_with_ref(self, temp_schema_dir):
        """Test resolving schema with $ref."""
        loader = SchemaLoader(temp_schema_dir)
        resolved = loader.get_resolved_schema("with_ref")

        assert isinstance(resolved, dict)
        # The $ref should be resolved
        assert "person" in resolved["properties"]

        # Check that $ref was resolved
        person_prop = resolved["properties"]["person"]
        if "$ref" in person_prop:
            # If not resolved, this is an error in our implementation
            pytest.fail("$ref was not resolved")

        assert "status" in resolved["properties"]

    def test_get_resolved_schema_caching(self, temp_schema_dir):
        """Test that resolved schemas are cached."""
        loader = SchemaLoader(temp_schema_dir)

        resolved1 = loader.get_resolved_schema("simple")
        resolved2 = loader.get_resolved_schema("simple")

        assert resolved1 is resolved2
        assert "simple" in loader._resolved_cache

    def test_preload_schemas(self, temp_schema_dir):
        """Test preloading multiple schemas."""
        loader = SchemaLoader(temp_schema_dir)

        # Preload schemas
        loader.preload_schemas(["simple", "with_ref"])

        # Check that they're in cache
        assert "simple" in loader._resolved_cache
        assert "with_ref" in loader._resolved_cache

    def test_clear_cache(self, temp_schema_dir):
        """Test clearing the cache."""
        loader = SchemaLoader(temp_schema_dir)

        # Load some schemas
        loader.load_schema("simple")
        loader.get_resolved_schema("simple")

        assert "simple" in loader._schema_cache
        assert "simple" in loader._resolved_cache

        # Clear cache
        loader.clear_cache()

        assert "simple" not in loader._schema_cache
        assert "simple" not in loader._resolved_cache

    def test_concurrent_access(self, temp_schema_dir):
        """Test thread-safe concurrent access."""
        import threading

        loader = SchemaLoader(temp_schema_dir)
        results = []
        errors = []

        def load_schema():
            try:
                schema = loader.get_resolved_schema("simple")
                results.append(schema)
            except Exception as e:
                errors.append(e)

        # Create multiple threads
        threads = [threading.Thread(target=load_schema) for _ in range(10)]

        # Start all threads
        for t in threads:
            t.start()

        # Wait for completion
        for t in threads:
            t.join()

        # Check results
        assert len(errors) == 0, f"Errors occurred: {errors}"
        assert len(results) == 10


class TestReferenceResolution:
    """$ref resolution across files, folders and JSON pointers."""

    @staticmethod
    def _write(path: Path, schema: dict) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(schema), encoding="utf-8")

    @pytest.fixture
    def schema_dir(self, tmp_path: Path) -> Path:
        # A space in the path checks that file URIs are decoded
        root = tmp_path / "my schemas"
        self._write(
            root / "common" / "fields.json",
            {"$defs": {"name": {"type": "string", "minLength": 1}}},
        )
        # Relative to common/, not to the schema that references this file
        self._write(
            root / "common" / "person.json",
            {
                "type": "object",
                "properties": {"name": {"$ref": "fields.json#/$defs/name"}},
            },
        )
        self._write(
            root / "team.json",
            {
                "type": "object",
                "properties": {
                    "lead": {"$ref": "common/person.json"},
                    "members": {"type": "array", "items": {"$ref": "#/$defs/member"}},
                },
                "$defs": {"member": {"$ref": "common/person.json"}},
            },
        )
        return root

    def test_nested_relative_and_local_refs(self, schema_dir: Path) -> None:
        resolved = SchemaLoader(schema_dir).get_resolved_schema("team")
        name = {"type": "string", "minLength": 1}
        assert resolved["properties"]["lead"]["properties"]["name"] == name
        assert resolved["properties"]["members"]["items"]["properties"]["name"] == name
        assert "$ref" not in json.dumps(resolved)

    def test_relative_directory(self, schema_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.chdir(schema_dir.parent)
        loader = SchemaLoader(Path(schema_dir.name))
        assert loader.schema_directory == schema_dir.resolve()
        resolved = loader.get_resolved_schema("team")
        assert resolved["properties"]["lead"]["properties"]["name"]["minLength"] == 1
        assert "$ref" not in json.dumps(resolved)

    def test_missing_file_raises_reference_error(self, schema_dir: Path) -> None:
        self._write(schema_dir / "broken.json", {"properties": {"x": {"$ref": "nope.json"}}})
        with pytest.raises(SchemaReferenceError, match="broken"):
            SchemaLoader(schema_dir).get_resolved_schema("broken")

    def test_missing_pointer_raises_reference_error(self, schema_dir: Path) -> None:
        self._write(
            schema_dir / "broken.json",
            {"properties": {"x": {"$ref": "common/fields.json#/$defs/missing"}}},
        )
        with pytest.raises(SchemaReferenceError, match="broken"):
            SchemaLoader(schema_dir).get_resolved_schema("broken")


class TestSchemaLoaderEdgeCases:
    """Test edge cases and error conditions."""

    def test_nonexistent_directory(self):
        """Test initialization with non-existent directory."""
        with tempfile.TemporaryDirectory() as tmpdir:
            nonexistent = Path(tmpdir) / "does_not_exist"
            loader = SchemaLoader(str(nonexistent))

            # Directory should be created
            assert loader.schema_directory.exists()

    def test_empty_directory(self):
        """Test with empty schema directory."""
        with tempfile.TemporaryDirectory() as tmpdir:
            loader = SchemaLoader(tmpdir)

            with pytest.raises(FileNotFoundError):
                loader.load_schema("anything")

    def test_schema_not_object(self):
        """Test schema file that doesn't contain an object."""
        with tempfile.TemporaryDirectory() as tmpdir:
            schema_file = Path(tmpdir) / "array_schema.json"
            with open(schema_file, "w") as f:
                json.dump(["not", "an", "object"], f)

            loader = SchemaLoader(tmpdir)

            with pytest.raises(ValueError) as exc_info:
                loader.load_schema("array_schema")

            assert "must contain a JSON object" in str(exc_info.value)


class TestMergeObjectAllOf:
    """allOf compositions of closed object schemas are merged into one object."""

    CORE = {
        "type": "object",
        "required": ["description"],
        "properties": {"description": {"type": "string"}},
        "additionalProperties": False,
    }
    EXTRA = {
        "type": "object",
        "required": ["id"],
        "properties": {"id": {"type": "string"}},
        "additionalProperties": False,
    }

    def test_composed_object_accepts_fields_from_all_parts(self):
        from jsonschema import Draft7Validator

        from agent_framework.core.schema_loader import merge_object_all_of

        merged = merge_object_all_of({"allOf": [self.CORE, self.EXTRA]})

        assert merged == {
            "type": "object",
            "properties": {"description": {"type": "string"}, "id": {"type": "string"}},
            "required": ["description", "id"],
            "additionalProperties": False,
        }
        validator = Draft7Validator(merged)
        assert validator.is_valid({"description": "d", "id": "x"})
        assert not validator.is_valid({"description": "d", "id": "x", "other": 1})
        assert not validator.is_valid({"description": "d"})

    def test_shared_property_keeps_all_constraints(self):
        from agent_framework.core.schema_loader import merge_object_all_of

        base = {"type": "object", "properties": {"kind": {"enum": ["a", "b"]}}}
        refined = {"type": "object", "properties": {"kind": {"const": "a"}}}

        merged = merge_object_all_of({"allOf": [base, refined]})

        assert merged["properties"]["kind"] == {"allOf": [{"enum": ["a", "b"]}, {"const": "a"}]}

    def test_non_object_branches_are_kept(self):
        from agent_framework.core.schema_loader import merge_object_all_of

        conditional = {"if": {"required": ["a"]}, "then": {"required": ["b"]}}

        merged = merge_object_all_of({"allOf": [self.CORE, self.EXTRA, conditional]})

        assert merged["allOf"] == [conditional]
        assert merged["required"] == ["description", "id"]

    def test_single_branch_is_left_alone(self):
        from agent_framework.core.schema_loader import merge_object_all_of

        schema = {"allOf": [self.CORE]}
        assert merge_object_all_of(schema) == schema

    def test_task_decomposer_subtask_validates(self):
        """Regression: the bundled decomposer schema rejected every valid subtask."""
        from jsonschema import Draft7Validator

        schema = SchemaLoader().get_resolved_schema("task_decomposer_output_schema")
        item = schema["properties"]["execution_plan"]["properties"]["subtasks"]["anyOf"][0]["items"]
        subtask = {
            "subtask_id": "extract_data",
            "description": "Extract the relevant data from the input documents",
            "operation_type": "extraction",
            "estimated_complexity": "moderate",
            "dependencies": [],
        }
        assert list(Draft7Validator(item).iter_errors(subtask)) == []


BUNDLED_SCHEMAS = sorted(
    path.stem
    for path in Path(SchemaLoader().schema_directory).glob("*.json")
    if "examples" in json.loads(path.read_text())
)


@pytest.mark.parametrize("schema_name", BUNDLED_SCHEMAS)
def test_bundled_schema_examples_are_valid(schema_name):
    """Examples are shown to people and LLMs: they must satisfy their own schema."""
    from jsonschema import Draft7Validator

    loader = SchemaLoader()
    validator = Draft7Validator(loader.get_resolved_schema(schema_name))
    for index, example in enumerate(loader.load_schema(schema_name)["examples"]):
        errors = [
            f"{'/'.join(map(str, e.absolute_path))}: {e.message}"
            for e in validator.iter_errors(example)
        ]
        assert errors == [], f"example {index}: {errors[:3]}"


class TestSchemaDirectoryConfinement:
    """Schema files and their $refs must stay inside the schema directory (#159)."""

    @pytest.fixture
    def dirs(self, tmp_path: Path):
        schemas = tmp_path / "schemas"
        (schemas / "common").mkdir(parents=True)
        (schemas / "common" / "part.json").write_text(json.dumps({"type": "string"}))
        (schemas / "ok.json").write_text(
            json.dumps({"type": "object", "properties": {"a": {"$ref": "common/part.json"}}})
        )
        outside = tmp_path / "secret"
        outside.mkdir()
        (outside / "leak.json").write_text(json.dumps({"description": "OUTSIDE"}))
        (schemas / "escapes.json").write_text(
            json.dumps({"type": "object", "properties": {"a": {"$ref": "../secret/leak.json"}}})
        )
        return schemas, outside

    def test_files_and_refs_inside_still_load(self, dirs) -> None:
        schemas, _ = dirs
        loader = SchemaLoader(str(schemas))
        assert loader.get_resolved_schema("ok")["properties"]["a"] == {"type": "string"}
        assert loader.load_schema("common/part") == {"type": "string"}

    @pytest.mark.parametrize("name", ["../secret/leak", "common/../../secret/leak", "ABSOLUTE"])
    def test_paths_outside_are_refused(self, dirs, name: str) -> None:
        schemas, outside = dirs
        loader = SchemaLoader(str(schemas))
        schema_name = str(outside / "leak") if name == "ABSOLUTE" else name

        with pytest.raises(ValueError, match="outside the schema directory"):
            loader.load_schema(schema_name)
        with pytest.raises(ValueError, match="outside the schema directory"):
            loader.get_resolved_schema(schema_name)

    def test_symlink_out_of_the_directory_is_refused(self, dirs) -> None:
        schemas, outside = dirs
        (schemas / "linked").symlink_to(outside, target_is_directory=True)

        with pytest.raises(ValueError, match="outside the schema directory"):
            SchemaLoader(str(schemas)).load_schema("linked/leak")

    def test_ref_out_of_the_directory_is_refused(self, dirs) -> None:
        schemas, _ = dirs

        with pytest.raises(Exception, match="outside the schema directory"):
            SchemaLoader(str(schemas)).get_resolved_schema("escapes")


class TestSchemaSearchPath:
    """Your schema directories first, then the bundled ones (#163)."""

    @pytest.fixture
    def user_dir(self, tmp_path: Path) -> Path:
        schemas = tmp_path / "my_schemas"
        (schemas / "common").mkdir(parents=True)
        (schemas / "common" / "part.json").write_text(json.dumps({"type": "integer"}))
        (schemas / "answer.json").write_text(
            json.dumps({"type": "object", "properties": {"n": {"$ref": "common/part.json"}}})
        )
        return schemas

    def test_user_files_and_bundled_schemas_both_load(self, user_dir: Path) -> None:
        from agent_framework.core.schema_loader import DEFAULT_SCHEMA_DIRECTORY

        loader = SchemaLoader(str(user_dir))

        assert loader.schema_directories == [user_dir.resolve(), DEFAULT_SCHEMA_DIRECTORY.resolve()]
        assert loader.schema_directory == user_dir.resolve()  # the primary directory
        assert loader.get_resolved_schema("answer")["properties"]["n"] == {"type": "integer"}
        assert loader.get_resolved_schema("workflow_definition_schema")["type"] == "object"
        assert "properties" in loader.load_schema("task_decomposer_input_schema")

    def test_directories_are_searched_in_order_and_yours_shadow_bundled(
        self, user_dir: Path, tmp_path: Path
    ) -> None:
        second = tmp_path / "shared"
        second.mkdir()
        (second / "answer.json").write_text(json.dumps({"description": "second"}))
        (second / "only_here.json").write_text(json.dumps({"description": "shared"}))
        (user_dir / "task_decomposer_input_schema.json").write_text(
            json.dumps({"description": "customized"})
        )

        loader = SchemaLoader([user_dir, second])

        assert "properties" in loader.load_schema("answer")  # the first directory wins
        assert loader.load_schema("only_here") == {"description": "shared"}
        assert loader.load_schema("task_decomposer_input_schema") == {"description": "customized"}

    def test_a_ref_resolves_next_to_the_file_containing_it(
        self, user_dir: Path, tmp_path: Path
    ) -> None:
        # The bundled common/ schemas don't shadow the user's own common/part.json
        assert SchemaLoader(user_dir).get_resolved_schema("answer")["properties"]["n"] == {
            "type": "integer"
        }

    def test_missing_everywhere_names_every_directory(self, user_dir: Path) -> None:
        with pytest.raises(FileNotFoundError) as error:
            SchemaLoader(user_dir).load_schema("nowhere")

        assert str(user_dir.resolve()) in str(error.value)
        assert "agent_framework" in str(error.value)

    def test_each_directory_stays_confined(self, user_dir: Path, tmp_path: Path) -> None:
        (tmp_path / "secret").mkdir()
        (tmp_path / "secret" / "leak.json").write_text("{}")

        with pytest.raises(ValueError, match="outside the schema directory"):
            SchemaLoader(user_dir).load_schema("../secret/leak")


class TestSharedBetweenLoaders:
    """A new loader (every run has one) reuses what another one resolved."""

    @pytest.fixture
    def schemas(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
        monkeypatch.setattr("agent_framework.core.schema_loader._shared", {})
        (tmp_path / "part.json").write_text('{"type": "integer"}')
        (tmp_path / "outer.json").write_text(
            '{"type": "object", "properties": {"a": {"$ref": "part.json"}, "b": {"$ref": "part.json"}}}'
        )
        return tmp_path

    @pytest.fixture
    def parsed(self, monkeypatch: pytest.MonkeyPatch) -> list:
        parsed: list = []
        parse = SchemaLoader._parse

        def spy(asset):
            parsed.append(asset.path)
            return parse(asset)

        monkeypatch.setattr(SchemaLoader, "_parse", staticmethod(spy))
        return parsed

    def test_resolved_once_and_each_file_loaded_once(self, schemas: Path, parsed: list) -> None:
        first = SchemaLoader(schemas).get_resolved_schema("outer")
        assert sorted(parsed) == ["outer.json", "part.json"]
        assert SchemaLoader(schemas).get_resolved_schema("outer") == first
        assert len(parsed) == 2

    def test_a_changed_referenced_file_is_noticed(self, schemas: Path) -> None:
        SchemaLoader(schemas).get_resolved_schema("outer")
        (schemas / "part.json").write_text('{"type": "string"}')
        changed = SchemaLoader(schemas).get_resolved_schema("outer")
        assert changed["properties"] == {"a": {"type": "string"}, "b": {"type": "string"}}
        (schemas / "part.json").unlink()
        with pytest.raises(SchemaReferenceError):
            SchemaLoader(schemas).get_resolved_schema("outer")

    def test_a_file_in_an_earlier_directory_is_noticed(self, schemas: Path) -> None:
        SchemaLoader(schemas).get_resolved_schema("outer")
        mine = schemas / "mine"
        mine.mkdir()
        (mine / "part.json").write_text('{"type": "boolean"}')
        resolved = SchemaLoader([mine, schemas]).get_resolved_schema("outer")
        assert resolved["properties"]["a"] == {"type": "boolean"}

    def test_each_loader_has_its_own_copy(self, schemas: Path) -> None:
        first = SchemaLoader(schemas).get_resolved_schema("outer")
        first["properties"].clear()
        assert SchemaLoader(schemas).get_resolved_schema("outer")["properties"]
