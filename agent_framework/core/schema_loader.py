"""Schema Loader for Agent Framework.

This module provides schema loading and reference resolution functionality.
"""

import json
from pathlib import Path
from threading import Lock
from typing import Any, Dict, Optional, Union, cast

from jsonschema import Draft7Validator, RefResolver
from jsonschema.exceptions import RefResolutionError, SchemaError

#: Directory holding the schemas shipped with the package.
DEFAULT_SCHEMA_DIRECTORY = Path(__file__).resolve().parent.parent / "schemas"


class SchemaLoader:
    """Loads JSON schemas from directory and resolves references.

    This class is responsible for:
    - Loading JSON schema files from disk
    - Resolving $ref pointers within schemas
    - Caching loaded and resolved schemas for performance
    - Thread-safe operations

    The SchemaLoader is thread-safe and supports concurrent usage.

    Attributes:
        schema_directory: Path to the directory containing schema files
        _schema_cache: Cache of loaded raw schemas
        _resolved_cache: Cache of fully resolved schemas
        _lock: Thread lock for cache operations

    Example:
        >>> loader = SchemaLoader("./schemas")
        >>> raw_schema = loader.load_schema("task_decomposer_output")
        >>> resolved = loader.get_resolved_schema("task_decomposer_output")
    """

    def __init__(self, schema_directory: Optional[Union[str, Path]] = None):
        """Initialize the SchemaLoader.

        Args:
            schema_directory: Path to directory containing schema files.
                Defaults to the schemas bundled with the agent_framework
                package. A custom directory will be created if it
                doesn't exist.

        Raises:
            ValueError: If schema_directory path is invalid
        """
        if schema_directory is None:
            schema_directory = DEFAULT_SCHEMA_DIRECTORY
        self.schema_directory = Path(schema_directory)
        self._schema_cache: Dict[str, Dict[str, Any]] = {}
        self._resolved_cache: Dict[str, Dict[str, Any]] = {}
        self._lock = Lock()

        # Create schema directory if it doesn't exist
        self.schema_directory.mkdir(parents=True, exist_ok=True)

    def load_schema(self, schema_name: str) -> Dict[str, Any]:
        """Load a JSON schema file from disk.

        This method loads the raw schema without resolving $ref pointers.
        Use get_resolved_schema() for a fully resolved schema.

        Args:
            schema_name: Name of the schema file (with or without .json extension)

        Returns:
            Raw schema dictionary loaded from file

        Raises:
            FileNotFoundError: If schema file doesn't exist
            json.JSONDecodeError: If schema file contains invalid JSON

        Example:
            >>> schema = loader.load_schema("task_decomposer_output")
        """
        # Check cache first
        if schema_name in self._schema_cache:
            return self._schema_cache[schema_name]

        # Normalize schema name (add .json if missing)
        if not schema_name.endswith(".json"):
            schema_file = schema_name + ".json"
        else:
            schema_file = schema_name
            schema_name = schema_name[:-5]  # Remove .json for cache key

        schema_path = self.schema_directory / schema_file

        # Check if file exists
        if not schema_path.exists():
            raise FileNotFoundError(
                f"Schema file not found: {schema_path}\n"
                f"Schema directory: {self.schema_directory}\n"
                f"Looking for: {schema_file}"
            )

        # Load schema from file
        try:
            with open(schema_path, encoding="utf-8") as f:
                schema = json.load(f)
        except json.JSONDecodeError as e:
            raise json.JSONDecodeError(
                f"Invalid JSON in schema file {schema_path}: {e.msg}", e.doc, e.pos
            ) from e

        # Validate that loaded data is a dict
        if not isinstance(schema, dict):
            raise ValueError(
                f"Schema file {schema_path} must contain a JSON object, got {type(schema).__name__}"
            )

        # Cache and return
        with self._lock:
            self._schema_cache[schema_name] = schema

        return schema

    def get_resolved_schema(self, schema_name: str) -> Dict[str, Any]:
        """Get a fully resolved schema with all $ref pointers expanded.

        This method resolves all $ref pointers in the schema, including
        nested references and references to external files. The resolved
        schema is cached for performance.

        Args:
            schema_name: Name of the schema file (with or without .json extension)

        Returns:
            Fully resolved schema dictionary with all $ref expanded

        Raises:
            FileNotFoundError: If schema file doesn't exist
            RefResolutionError: If a $ref cannot be resolved
            SchemaError: If the schema itself is invalid

        Example:
            >>> resolved = loader.get_resolved_schema("task_decomposer_output")
        """
        # Normalize schema name
        normalized_name = schema_name.replace(".json", "")

        # Check cache first
        if normalized_name in self._resolved_cache:
            return self._resolved_cache[normalized_name]

        # Load raw schema
        schema = self.load_schema(normalized_name)

        # Create resolver for this schema
        schema_path = self.schema_directory / f"{normalized_name}.json"
        schema_uri = schema_path.as_uri()

        # Create a custom resolver that can handle relative paths
        resolver = RefResolver(
            base_uri=schema_uri,
            referrer=schema,
            store={},
            handlers={"file": self._file_uri_handler},
        )

        # Resolve all references
        try:
            resolved_schema = self._resolve_refs(schema, resolver)
        except RefResolutionError as e:
            raise RefResolutionError(
                f"Failed to resolve $ref in schema '{normalized_name}': {e}"
            ) from e

        # Combine allOf object compositions into single objects
        resolved_schema = merge_object_all_of(resolved_schema)

        # Validate the resolved schema
        try:
            Draft7Validator.check_schema(resolved_schema)
        except SchemaError as e:
            raise SchemaError(f"Invalid schema '{normalized_name}' after resolution: {e}") from e

        # Cache and return
        with self._lock:
            self._resolved_cache[normalized_name] = resolved_schema

        return cast("Dict[str, Any]", resolved_schema)

    def preload_schemas(self, schema_names: list[str]) -> None:
        """Preload and resolve multiple schemas for better performance.

        This method loads and resolves multiple schemas in advance,
        useful for initialization to avoid lazy-loading delays.

        Args:
            schema_names: List of schema names to preload

        Raises:
            FileNotFoundError: If any schema file doesn't exist
            RefResolutionError: If any $ref cannot be resolved
            SchemaError: If any schema is invalid

        Example:
            >>> loader.preload_schemas([
            ...     "task_decomposer_input",
            ...     "task_decomposer_output"
            ... ])
        """
        for schema_name in schema_names:
            self.get_resolved_schema(schema_name)

    def clear_cache(self) -> None:
        """Clear all cached schemas.

        This forces schemas to be reloaded from disk on next access.
        Useful for development when schemas are being modified.

        Example:
            >>> loader.clear_cache()  # Reload schemas from disk
        """
        with self._lock:
            self._schema_cache.clear()
            self._resolved_cache.clear()

    def _resolve_refs(self, schema: Any, resolver: RefResolver) -> Any:
        """Recursively resolve all $ref pointers in a schema.

        Args:
            schema: Schema or sub-schema to resolve
            resolver: RefResolver instance for resolving references

        Returns:
            Resolved schema with all $ref expanded
        """
        if isinstance(schema, dict):
            if "$ref" in schema:
                # Resolve the reference
                ref_url = schema["$ref"]
                with resolver.resolving(ref_url) as resolved:
                    # Recursively resolve the referenced schema
                    return self._resolve_refs(resolved, resolver)
            else:
                # Recursively resolve nested objects
                return {key: self._resolve_refs(value, resolver) for key, value in schema.items()}
        elif isinstance(schema, list):
            # Recursively resolve arrays
            return [self._resolve_refs(item, resolver) for item in schema]
        else:
            # Return primitive values as-is
            return schema

    def _file_uri_handler(self, uri: str) -> Dict[str, Any]:
        """Handle file:// URI references.

        Args:
            uri: File URI to load

        Returns:
            Loaded schema from file
        """
        # Convert file:// URI to path
        if uri.startswith("file://"):
            path = Path(uri[7:])  # Remove 'file://'
        else:
            path = Path(uri)

        # Load and return schema
        with open(path, encoding="utf-8") as f:
            return cast("Dict[str, Any]", json.load(f))


#: Keywords an allOf branch may contain to be merged into a single object schema.
_MERGEABLE_KEYWORDS = frozenset(
    {
        "type",
        "properties",
        "required",
        "additionalProperties",
        "description",
        "title",
        "$comment",
        "examples",
        "default",
    }
)


def _is_mergeable_object_branch(branch: Any) -> bool:
    """Whether an allOf branch is a plain object schema that can be merged."""
    return (
        isinstance(branch, dict)
        and set(branch) <= _MERGEABLE_KEYWORDS
        and branch.get("type", "object") == "object"
        and not isinstance(branch.get("additionalProperties"), dict)
    )


def merge_object_all_of(schema: Any) -> Any:
    """Merge ``allOf`` compositions of object schemas into one object schema.

    The shared schemas compose objects as ``allOf: [core, {extra fields}]``
    where every part declares ``additionalProperties: false``. In JSON Schema
    each part is checked on its own, so each part rejects the other's fields
    and no object containing fields from both parts can be valid.

    This framework treats such an ``allOf`` as object composition instead:
    properties and required fields are combined, and the result is closed
    (``additionalProperties: false``) if any part was closed. A property
    declared in several parts must satisfy all of its declarations. Branches
    that are not plain object schemas (``if``/``then``, ``oneOf``, ...) are
    left in ``allOf`` unchanged. The result is also flat, which suits strict
    structured-output decoding.

    Args:
        schema: A schema with all $ref pointers already resolved

    Returns:
        The schema with mergeable allOf compositions flattened
    """
    if isinstance(schema, list):
        return [merge_object_all_of(item) for item in schema]
    if not isinstance(schema, dict):
        return schema

    schema = {key: merge_object_all_of(value) for key, value in schema.items()}
    branches = schema.get("allOf")
    if not isinstance(branches, list):
        return schema

    mergeable = [branch for branch in branches if _is_mergeable_object_branch(branch)]
    if len(mergeable) < 2:
        return schema

    remaining = [branch for branch in branches if not _is_mergeable_object_branch(branch)]
    # The schema's own keywords (besides allOf) take part in the merge as well
    own = {key: value for key, value in schema.items() if key != "allOf"}
    parts = mergeable + ([own] if _is_mergeable_object_branch(own) else [])
    rest = {} if _is_mergeable_object_branch(own) else own

    merged: Dict[str, Any] = {"type": "object"}
    properties: Dict[str, Any] = {}
    required: list = []
    closed = False
    for part in parts:
        for key in ("description", "title", "$comment", "examples", "default"):
            if key in part:
                merged[key] = part[key]  # later parts (the schema itself) win
        for name, prop_schema in part.get("properties", {}).items():
            if name not in properties:
                properties[name] = prop_schema
            elif properties[name] != prop_schema:
                properties[name] = merge_object_all_of({"allOf": [properties[name], prop_schema]})
        for name in part.get("required", []):
            if name not in required:
                required.append(name)
        if part.get("additionalProperties") is False:
            closed = True

    if properties:
        merged["properties"] = properties
    if required:
        merged["required"] = required
    if closed:
        merged["additionalProperties"] = False

    result = {**rest, **merged}
    if remaining:
        result["allOf"] = remaining
    return result
