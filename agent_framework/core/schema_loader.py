"""Schema Loader for Agent Framework.

This module provides schema loading and reference resolution functionality.
"""

import json
from pathlib import Path
from threading import Lock
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Sequence, Union, cast
from urllib.parse import urlparse
from urllib.request import url2pathname

from jsonschema import Draft7Validator
from jsonschema.exceptions import SchemaError
from referencing import Registry, Resource
from referencing.exceptions import Unresolvable
from referencing.jsonschema import DRAFT7

if TYPE_CHECKING:
    from referencing._core import Resolver  # not re-exported by referencing

#: Directory holding the schemas shipped with the package.
DEFAULT_SCHEMA_DIRECTORY = Path(__file__).resolve().parent.parent / "schemas"


class SchemaReferenceError(Exception):
    """A ``$ref`` in a schema cannot be resolved."""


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

    def __init__(
        self,
        schema_directory: Optional[Union[str, Path, Sequence[Union[str, Path]]]] = None,
    ):
        """Initialize the SchemaLoader.

        Args:
            schema_directory: Directory, or list of directories, with your
                schema files. Schemas are looked up in these directories in
                order, then in the schemas bundled with the agent_framework
                package, so the framework's own schemas always load and yours
                take precedence over bundled ones of the same name. Each
                lookup stays inside the directory it is made in. Relative
                paths are resolved against the current working directory; the
                first directory is created if it doesn't exist. Defaults to
                the bundled schemas only.

        Raises:
            ValueError: If schema_directory path is invalid
        """
        self.schema_directories = _search_path(schema_directory, DEFAULT_SCHEMA_DIRECTORY)
        #: The first (primary) directory
        self.schema_directory = self.schema_directories[0]
        self._schema_cache: Dict[str, Dict[str, Any]] = {}
        self._resolved_cache: Dict[str, Dict[str, Any]] = {}
        self._lock = Lock()

        # Create the primary schema directory if it doesn't exist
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

        schema_path = self._find(schema_file)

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

    def _find(self, schema_file: str) -> Path:
        """The first schema file named ``schema_file`` in the search directories.

        A name that leaves a directory (``..``, an absolute path or a symlink
        out of it), whatever a workflow says, raises ValueError.

        Raises:
            FileNotFoundError: If no directory has the file
        """
        for directory in self.schema_directories:
            path = directory / schema_file
            if not path.resolve().is_relative_to(directory):
                raise ValueError(f"Schema file {path} is outside the schema directory {directory}")
            if path.exists():
                return path
        raise FileNotFoundError(
            f"Schema file not found: {schema_file}\n"
            f"Searched: {', '.join(str(d) for d in self.schema_directories)}"
        )

    def _inside(self, path: Path) -> Path:
        """``path`` if it resolves inside one of the schema directories, else ValueError.

        Keeps ``$ref`` targets inside the directories: no ``..``, absolute
        paths or symlinks out of them, whatever a schema says.
        """
        resolved = path.resolve()
        if not any(resolved.is_relative_to(d) for d in self.schema_directories):
            raise ValueError(
                f"Schema file {path} is outside the schema directory "
                f"({', '.join(str(d) for d in self.schema_directories)})"
            )
        return path

    def _retrieve_file(self, uri: str) -> Resource[Any]:
        """Load the schema behind a ``file://`` URI for the reference registry."""
        parsed = urlparse(uri)
        if parsed.scheme != "file":
            raise ValueError(f"Only file references are supported, got {uri!r}")
        with open(self._inside(Path(url2pathname(parsed.path))), encoding="utf-8") as f:
            return Resource.from_contents(json.load(f), default_specification=DRAFT7)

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
            SchemaReferenceError: If a $ref cannot be resolved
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

        # Create resolver for this schema (relative $refs resolve next to its file)
        schema_uri = self._find(f"{normalized_name}.json").as_uri()

        # Relative $refs resolve against the file that contains them; other
        # files are loaded on demand. (`retrieve` is the documented attrs alias
        # of Registry._retrieve, which mypy does not see.)
        registry: Registry[Any] = Registry(
            retrieve=self._retrieve_file,  # type: ignore[call-arg]
        ).with_resource(schema_uri, Resource.from_contents(schema, default_specification=DRAFT7))

        # Resolve all references
        try:
            resolved_schema = self._resolve_refs(schema, registry.resolver(base_uri=schema_uri))
        except Unresolvable as e:
            root: BaseException = e  # the innermost cause says why (e.g. outside the directory)
            while root.__cause__ is not None:
                root = root.__cause__
            cause = f" ({root})" if root is not e else ""
            raise SchemaReferenceError(
                f"Failed to resolve $ref in schema '{normalized_name}': {e}{cause}"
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
            SchemaReferenceError: If any $ref cannot be resolved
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

    def _resolve_refs(self, schema: Any, resolver: "Resolver[Any]") -> Any:
        """Recursively resolve all $ref pointers in a schema.

        Args:
            schema: Schema or sub-schema to resolve
            resolver: Resolver whose base URI is the file the schema came from

        Returns:
            Resolved schema with all $ref expanded
        """
        if isinstance(schema, dict):
            if "$ref" in schema:
                # Resolve the reference
                resolved = resolver.lookup(schema["$ref"])
                # Recursively resolve the referenced schema relative to its own file
                return self._resolve_refs(resolved.contents, resolved.resolver)
            else:
                # Recursively resolve nested objects
                return {key: self._resolve_refs(value, resolver) for key, value in schema.items()}
        elif isinstance(schema, list):
            # Recursively resolve arrays
            return [self._resolve_refs(item, resolver) for item in schema]
        else:
            # Return primitive values as-is
            return schema


def _search_path(
    directories: Optional[Union[str, Path, Sequence[Union[str, Path]]]], bundled: Path
) -> List[Path]:
    """The given directories (one or a list), resolved, then the bundled one, once each."""
    if directories is None:
        given: List[Union[str, Path]] = []
    elif isinstance(directories, (str, Path)):
        given = [directories]
    else:
        given = list(directories)
    path = [Path(d).resolve() for d in given] + [bundled.resolve()]
    return list(dict.fromkeys(path))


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
