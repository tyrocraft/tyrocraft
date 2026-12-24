"""SchemaLoader: cached schema files, with ``$ref`` resolved and object ``allOf`` merged.

This module provides schema loading and reference resolution functionality.
"""

import json
import pickle
from pathlib import Path
from threading import Lock
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Sequence, Tuple, Union, cast
from urllib.parse import unquote, urlparse

from jsonschema import Draft7Validator
from jsonschema.exceptions import SchemaError
from referencing import Registry, Resource
from referencing.exceptions import Unresolvable
from referencing.jsonschema import DRAFT7

from .assets import Asset, AssetCatalog, AssetError, DirectoryAssets

if TYPE_CHECKING:
    from referencing._core import Resolver  # not re-exported by referencing

#: Directory holding the schemas shipped with the package.
DEFAULT_SCHEMA_DIRECTORY = Path(__file__).resolve().parent.parent / "schemas"
#: The base URI of schemas for $ref resolution: the asset path follows it. A
#: relative $ref that leaves the assets ends up outside it and is refused.
_ASSET_BASE = "file:///assets/"

#: Resolved schemas of the whole process, as every run may have a loader of its own: by
#: name and content hash, the hashes of the files the schema was made of (by path) and the
#: schema, pickled (each loader gets a copy). A loader reuses one whose files are unchanged.
_shared: Dict[Tuple[str, str], Tuple[Dict[str, str], bytes]] = {}
_shared_lock = Lock()
_MAX_SHARED = 256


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
        assets: Optional[AssetCatalog] = None,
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
            assets: Instead of directories, the project's asset catalog (e.g.
                assets kept in the store, with the bundled ones as fallback)

        Raises:
            ValueError: If schema_directory path is invalid, or both are given
        """
        if assets is not None and schema_directory is not None:
            raise ValueError("Pass schema_directory or assets, not both")
        #: The directories searched, in order (empty with ``assets``)
        self.schema_directories: List[Path] = []
        if assets is None:
            self.schema_directories = _search_path(schema_directory, DEFAULT_SCHEMA_DIRECTORY)
            # Create the primary schema directory if it doesn't exist
            self.schema_directories[0].mkdir(parents=True, exist_ok=True)
            assets = AssetCatalog(
                DirectoryAssets({"schema": self.schema_directories}, read_only=True)
            )
        #: The first (primary) directory, if schemas come from directories
        self.schema_directory: Optional[Path] = next(iter(self.schema_directories), None)
        #: Where schemas are read from: every lookup goes through it
        self.assets = assets
        self._schema_cache: Dict[str, Dict[str, Any]] = {}
        self._resolved_cache: Dict[str, Dict[str, Any]] = {}
        self._lock = Lock()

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

        schema = self._parse(self._find(schema_file))

        # Cache and return
        with self._lock:
            self._schema_cache[schema_name] = schema

        return schema

    def _searched(self) -> str:
        if self.schema_directories:
            return ", ".join(str(d) for d in self.schema_directories)
        return ", ".join(source.__class__.__name__ for source in self.assets.sources)

    def _find(self, schema_file: str) -> Asset:
        """The schema at path ``schema_file`` (the first source that has it).

        A name that leaves the schemas (``..``, an absolute path or a symlink
        out of a directory), whatever a workflow says, raises ValueError.

        Raises:
            FileNotFoundError: If no source has the schema
        """
        try:
            asset = self.assets.find("schema", schema_file)
        except AssetError as e:
            raise ValueError(
                f"Schema {schema_file!r} is outside the schema directory or not a valid name: {e}"
            ) from None
        if asset is None:
            raise FileNotFoundError(
                f"Schema file not found: {schema_file}\nSearched: {self._searched()}"
            )
        return asset

    @staticmethod
    def _parse(asset: Asset) -> Dict[str, Any]:
        """The schema's JSON object; JSONDecodeError or ValueError otherwise."""
        where = f"{asset.source}/{asset.path}" if asset.source != "store" else asset.path
        try:
            schema = json.loads(asset.content)
        except json.JSONDecodeError as e:
            raise json.JSONDecodeError(
                f"Invalid JSON in schema file {where}: {e.msg}", e.doc, e.pos
            ) from e
        if not isinstance(schema, dict):
            raise ValueError(
                f"Schema file {where} must contain a JSON object, got {type(schema).__name__}"
            )
        return schema

    def _retrieve(self, uri: str) -> Asset:
        """The schema a ``$ref`` URI names, for the reference registry.

        Only schemas of the catalog: ``_ASSET_BASE`` + path. A relative ``$ref``
        that leaves the schemas, or any other URI, raises ValueError.
        """
        parsed = urlparse(uri)
        if parsed.scheme != "file" or not uri.startswith(_ASSET_BASE):
            raise ValueError(
                f"$ref {uri!r} is outside the schema directory: "
                "only schemas next to it can be referenced"
            )
        return self._find(unquote(uri[len(_ASSET_BASE) :]))

    def get_resolved_schema(self, schema_name: str) -> Dict[str, Any]:
        """Get a fully resolved schema with all $ref pointers expanded.

        This method resolves all $ref pointers in the schema, including
        nested references and references to external files. The resolved
        schema is cached for performance, also for the process's other loaders:
        a new loader resolves it again only if one of its files changed.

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

        root_asset = self._find(f"{normalized_name}.json")
        key = (normalized_name, root_asset.hash)
        resolved_schema = self._unchanged(key)
        if resolved_schema is not None:
            with self._lock:
                return self._resolved_cache.setdefault(normalized_name, resolved_schema)

        # Load raw schema
        schema = self._parse(root_asset)
        with self._lock:
            self._schema_cache[normalized_name] = schema

        # Create resolver for this schema (relative $refs resolve next to it)
        schema_uri = _ASSET_BASE + root_asset.path
        files: Dict[str, str] = {}  # the hash of each file a $ref names, by path
        loaded: Dict[str, Resource[Any]] = {}  # each loaded once: the registry keeps none

        def retrieve(uri: str) -> Resource[Any]:
            if uri not in loaded:
                asset = self._retrieve(uri)
                files[asset.path] = asset.hash
                loaded[uri] = Resource.from_contents(
                    self._parse(asset), default_specification=DRAFT7
                )
            return loaded[uri]

        # Relative $refs resolve against the file that contains them; other
        # files are loaded on demand. (`retrieve` is the documented attrs alias
        # of Registry._retrieve, which mypy does not see.)
        registry: Registry[Any] = Registry(
            retrieve=retrieve,  # type: ignore[call-arg]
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
        with _shared_lock:
            _shared.pop(key, None)
            while len(_shared) >= _MAX_SHARED:
                del _shared[next(iter(_shared))]  # the oldest
            _shared[key] = (files, pickle.dumps(resolved_schema, pickle.HIGHEST_PROTOCOL))
        with self._lock:
            self._resolved_cache[normalized_name] = resolved_schema

        return cast("Dict[str, Any]", resolved_schema)

    def _unchanged(self, key: Tuple[str, str]) -> Optional[Dict[str, Any]]:
        """A copy of the schema some loader resolved under ``key``, None if there is none
        or a file it references is another one here."""
        with _shared_lock:
            files, pickled = _shared.get(key, ({}, None))
        if pickled is None:
            return None
        for path, content_hash in files.items():
            try:
                asset = self.assets.find("schema", path)
            except AssetError:  # resolving it raises the error to show
                return None
            if asset is None or asset.hash != content_hash:
                return None
        return cast("Dict[str, Any]", pickle.loads(pickled))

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
